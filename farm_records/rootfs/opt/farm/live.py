"""Doors, fans and cameras for the app's Live tab.

The app never talks to Home Assistant itself. It asks this helper (behind nginx at /live/), which:
  - checks who is asking (their app sign-in, the same cookie the records use),
  - checks what that person may do (the owner sets it in the app: Settings > Live, record settings/live),
  - presses the relay / reads the state / fetches the camera picture from Home Assistant,
  - logs every press in the records as devlog/<time>-<device> (only this helper can write those).

Grain fans on "auto" are switched here once a minute from the rule in settings/live and the weather station's
latest reading (weather/live). "On" and "Off" from the app are one-off presses (they leave auto); nothing is forced
while a fan isn't on auto, so switching it from Home Assistant still works as before.

Requests come in only over the network, never from a queue: with no signal the app can't press anything.
"""
import json, base64, os, re, sys, threading, time, datetime, urllib.request, urllib.error, urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HA = os.environ.get("HA_API", "http://supervisor/core/api")
HA_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
COUCH_ROOT = os.environ.get("COUCH_ROOT", "http://127.0.0.1:5984")
COUCH = COUCH_ROOT + "/farm"
PORT = int(os.environ.get("LIVE_PORT", "8097"))
STATE = os.environ.get("LIVE_STATE", "/data/live_state.json")
EVERY = int(os.environ.get("LIVE_EVERY", "60"))
try:
    PW = open(os.environ.get("ADMIN_PW_FILE", "/data/admin_password")).read().strip()
except Exception:
    PW = ""
AUTH = "Basic " + base64.b64encode(("admin:" + PW).encode()).decode()
LOCK = threading.Lock()
# what each kind of device can be asked to do, and the level needed
ACTS = {"door": ("open", "close", "stop"), "fan": ("auto", "on", "off")}
LEVEL = {"none": 0, "see": 1, "use": 2}


def log(*a):
    print("[farm] live:", *a, flush=True)


def now_ms():
    return int(time.time() * 1000)


# ---------------- records (CouchDB)
def couch(method, path, body=None, root=False, headers=None):
    h = {"Authorization": AUTH, "Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request((COUCH_ROOT if root else COUCH) + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(), headers=h)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except Exception as e:
        return 0, {"error": repr(e)}


def record(key):
    st, doc = couch("GET", "/" + urllib.parse.quote(key, safe=""))
    return doc.get("d") if st == 200 else None


def put_record(key, value):
    st, res = couch("PUT", "/" + urllib.parse.quote(key, safe=""), {"_id": key, "d": value, "by": "farm-server", "at": now_ms()})
    if st not in (200, 201):
        log("couldn't save", key, st, res)


_SET = {"at": 0, "v": None}


def settings():
    """settings/live, read again at most every 5 seconds."""
    if time.time() - _SET["at"] > 5:
        v = record("settings/live")
        _SET.update(at=time.time(), v=v if isinstance(v, dict) else {})
    return _SET["v"]


def devices():
    return [d for d in (settings().get("devices") or []) if isinstance(d, dict) and d.get("id") and d.get("kind") in ("door", "fan", "cam")]


def devlog(dev, act, by, ok, err=None, why=None):
    rec = {"dev": dev["id"], "name": dev.get("name") or dev["id"], "kind": dev["kind"], "act": act, "by": by,
           "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": bool(ok)}
    if err:
        rec["err"] = str(err)[:200]
    if why:
        rec["why"] = why
    put_record("devlog/%d-%s" % (now_ms(), dev["id"]), rec)


# ---------------- who is asking
_WHO = {}


def who(cookie):
    """The signed-in person behind this request's cookie: (name, roles), or None."""
    if not cookie or "AuthSession=" not in cookie:
        return None
    hit = _WHO.get(cookie)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    req = urllib.request.Request(COUCH_ROOT + "/_session", headers={"Cookie": cookie, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            ctx = json.loads(r.read()).get("userCtx") or {}
    except Exception:
        return None
    me = (ctx["name"], ctx.get("roles") or []) if ctx.get("name") else None
    _WHO[cookie] = (time.time(), me)
    if len(_WHO) > 200:
        _WHO.clear()
    return me


def level(me, dev):
    """none / see / use for this person and device. The owner can do everything; others as set in Settings > Live.
    Anyone who may work a door may also see that door's camera."""
    name, roles = me
    if "owner" in roles:
        return "use"
    people = settings().get("people") or {}
    mine = people.get(name) or {}
    lv = mine.get(dev["id"]) or "none"
    if dev["kind"] == "cam" and LEVEL.get(lv, 0) < 1:
        for d in devices():
            if d["kind"] == "door" and d.get("cam") == dev["id"] and LEVEL.get(mine.get(d["id"]) or "none", 0) >= 2:
                return "see"
    if dev["kind"] == "cam" and lv == "use":
        lv = "see"
    return lv if lv in LEVEL else "none"


# ---------------- Home Assistant
def ha(method, path, body=None, raw=False):
    req = urllib.request.Request(HA + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + HA_TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = r.read()
        return (data, r.headers.get("Content-Type", "image/jpeg")) if raw else json.loads(data or b"null")


def ha_state(eid):
    if not eid:
        return None
    try:
        return ha("GET", "/states/" + urllib.parse.quote(eid, safe=".:_"))
    except Exception:
        return None


def ha_press(eid, on=True, pulse=0):
    """Press a relay: switch/light/input_boolean on (and off again after `pulse` seconds), a button, a script, or a
    cover's open/close/stop. Raises if Home Assistant says no."""
    dom = eid.split(".", 1)[0]
    if dom in ("switch", "light", "input_boolean"):
        ha("POST", "/services/%s/turn_%s" % (dom, "on" if on else "off"), {"entity_id": eid})
        if on and pulse and pulse > 0:
            def off():
                time.sleep(min(float(pulse), 10))
                try:
                    ha("POST", "/services/%s/turn_off" % dom, {"entity_id": eid})
                except Exception as e:
                    log("couldn't release", eid, repr(e))
            threading.Thread(target=off, daemon=True).start()
    elif dom == "button":
        ha("POST", "/services/button/press", {"entity_id": eid})
    elif dom == "script":
        ha("POST", "/services/script/turn_on", {"entity_id": eid})
    else:
        raise ValueError("Can't press a " + dom)


def door_act(dev, act):
    eid = dev.get(act) or ""
    if eid.startswith("cover."):
        ha("POST", "/services/cover/%s_cover" % act, {"entity_id": eid})
        return
    if not eid:
        raise ValueError("No %s relay set" % act)
    ha_press(eid, True, float(dev.get("pulse", 1) or 0))


def door_state(dev):
    """open / closed / opening / closing, or None if there's no sensor."""
    s = ha_state(dev.get("state"))
    if not s:
        return None
    v = str(s.get("state", "")).lower()
    if v in ("open", "closed", "opening", "closing"):
        return v
    if v in ("on", "off"):
        return "open" if v == "on" else "closed"
    return None


def num(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


# ---------------- grain fans
def load_state():
    try:
        return json.load(open(STATE))
    except Exception:
        return {}


def save_state(s):
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(s, f)
    os.replace(tmp, STATE)


def fan_on(dev):
    s = ha_state(dev.get("sw"))
    if not s:
        return None
    v = str(s.get("state", "")).lower()
    return True if v == "on" else False if v == "off" else None


def weather():
    """The weather station's latest reading, if it's under 15 minutes old."""
    w = record("weather/live") or {}
    try:
        age = time.time() - datetime.datetime.strptime(w.get("at", ""), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    except ValueError:
        return None
    return w if age < 900 else None


def grain_temp(dev, rule):
    s = ha_state(dev.get("grain"))
    v = num(s.get("state")) if s else None
    return v if v is not None else num(rule.get("grainT"))


def fan_wants(dev, rule, w):
    """(on?, reason) from the rule. Missing figures mean off."""
    if not w or num(w.get("t")) is None:
        return False, "No weather reading"
    g = grain_temp(dev, rule)
    if g is None:
        return False, "No grain temperature"
    t, rh = num(w.get("t")), num(w.get("rh"))
    diff, max_rh, max_t, min_t = num(rule.get("diff")), num(rule.get("maxRh")), num(rule.get("maxT")), num(rule.get("minT"))
    if diff is None:
        return False, "No rule set"
    if max_rh is not None and rh is not None and rh > max_rh:
        return False, "Air too damp (%g%%)" % rh
    if max_t is not None and t > max_t:
        return False, "Air too warm (%g°C)" % t
    if min_t is not None and t < min_t:
        return False, "Air too cold (%g°C)" % t
    if t > g - diff:
        return False, "Air not cool enough (%g°C, grain %g°C)" % (t, g)
    return True, "Air %g°C, grain %g°C" % (t, g)


def fan_tick():
    st = load_state()
    fans = st.setdefault("fans", {})
    w = weather()
    for dev in devices():
        if dev["kind"] != "fan":
            continue
        f = fans.setdefault(dev["id"], {"mode": "hand"})
        on = fan_on(dev)
        # a change made outside the app (Home Assistant, the switch itself) is logged once
        if on is not None and f.get("seen") is not None and on != f.get("seen") and time.time() - f.get("sw_at", 0) > 90:
            devlog(dev, "on" if on else "off", "outside the app", True)
            f["sw_at"] = time.time()
        if on is not None:
            f["seen"] = on
        if f.get("mode") != "auto":
            f["why"] = ""
            continue
        rule = ((settings().get("rules") or {}).get(dev["id"])) or {}
        want, why = fan_wants(dev, rule, w)
        f["why"] = why
        gap = (num(rule.get("gap")) or 10) * 60
        if on is None or want == on or time.time() - f.get("sw_at", 0) < gap:
            continue
        try:
            ha_press(dev["sw"], want)
            f.update(sw_at=time.time(), seen=want)
            devlog(dev, "on" if want else "off", "auto", True, why=why)
            _LOG["at"] = 0
        except Exception as e:
            devlog(dev, "on" if want else "off", "auto", False, err=repr(e), why=why)
    save_state(st)


def tick_now():
    try:
        with LOCK:
            fan_tick()
    except Exception as e:
        log("fan check failed:", repr(e))


def fan_loop():
    while True:
        try:
            with LOCK:
                fan_tick()
        except Exception as e:
            log("fan check failed:", repr(e))
        time.sleep(EVERY)


# ---------------- the log, read back for the app (last presses, fan hours)
_LOG = {"at": 0, "rows": [], "names": {}}


def season_start():
    d = datetime.datetime.now(datetime.timezone.utc)
    y = d.year if d.month >= 9 else d.year - 1
    return datetime.datetime(y, 9, 1, tzinfo=datetime.timezone.utc)


def log_rows():
    """devlog records since 1 Sep (oldest first), read again at most every 20 seconds."""
    if time.time() - _LOG["at"] > 20:
        start = "devlog/%d" % int(season_start().timestamp() * 1000)
        q = "/_all_docs?include_docs=true&startkey=%s&endkey=%s" % (urllib.parse.quote(json.dumps(start)), urllib.parse.quote(json.dumps("devlog/\ufff0")))
        st, res = couch("GET", q)
        if st == 200:
            _LOG["rows"] = [r["doc"]["d"] for r in res.get("rows", []) if isinstance(r.get("doc", {}).get("d"), dict)]
            st, us = couch("GET", "/_users/_all_docs?include_docs=true", root=True)
            _LOG["names"] = {r["doc"]["name"]: r["doc"].get("fullname") or r["doc"]["name"] for r in (us.get("rows") or [])
                             if r.get("doc", {}).get("type") == "user"}
        _LOG["at"] = time.time()
    return _LOG["rows"]


def ts(x):
    try:
        return datetime.datetime.strptime(x, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def fan_hours(dev_id, on_now):
    """Hours run in the last 24 h and since 1 Sep, from the on/off entries in the log."""
    ev = [(ts(r.get("at")), r.get("act")) for r in log_rows() if r.get("dev") == dev_id and r.get("ok") and r.get("act") in ("on", "off")]
    ev = [e for e in ev if e[0]]
    now, day = time.time(), time.time() - 86400
    tot = last = 0.0
    start = None
    for t, a in ev:
        if a == "on" and start is None:
            start = t
        elif a == "off" and start is not None:
            tot += t - start
            last += max(0, t - max(start, day))
            start = None
    if start is not None and on_now:
        tot += now - start
        last += now - max(start, day)
    return round(last / 3600, 1), round(tot / 3600, 1)


def recent(ids, n=30):
    names = _LOG["names"]
    out = [dict(r, who=names.get(r.get("by"), r.get("by"))) for r in log_rows() if r.get("dev") in ids]
    return out[-n:][::-1]


# ---------------- the web side
LAST = {}


def state_for(me):
    st = load_state().get("fans", {})
    out = []
    for dev in devices():
        lv = level(me, dev)
        if lv == "none":
            continue
        x = {"id": dev["id"], "kind": dev["kind"], "name": dev.get("name") or dev["id"], "level": lv}
        if dev["kind"] == "door":
            x.update(cam=dev.get("cam") or "", state=door_state(dev), sensor=bool(dev.get("state")), stop=bool(dev.get("stop")))
        elif dev["kind"] == "fan":
            f = st.get(dev["id"], {})
            rule = ((settings().get("rules") or {}).get(dev["id"])) or {}
            w = weather() or {}
            x.update(on=fan_on(dev), mode=f.get("mode", "hand"), why=f.get("why", ""), store=dev.get("store") or "",
                     t=num(w.get("t")), rh=num(w.get("rh")), grain=grain_temp(dev, rule), grainSensor=bool(dev.get("grain")))
            x["h24"], x["hSeason"] = fan_hours(dev["id"], x["on"])
        out.append(x)
    return out


class H(BaseHTTPRequestHandler):
    server_version = "farm-live"

    def log_message(self, *a):
        pass

    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def me(self):
        m = who(self.headers.get("Cookie", ""))
        if not m:
            self.send(401, {"error": "Sign in again"})
        return m

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == "/ping":
            return self.send(200, {"ok": True})
        me = self.me()
        if not me:
            return
        if path == "/state":
            devs = state_for(me)
            return self.send(200, {"me": me[0], "owner": "owner" in me[1], "devices": devs, "log": recent({d["id"] for d in devs}), "at": now_ms()})
        m = re.match(r"^/cam/([A-Za-z0-9_-]+)\.jpg$", path)
        if m:
            dev = next((d for d in devices() if d["id"] == m.group(1) and d["kind"] == "cam"), None)
            if not dev or level(me, dev) == "none" or not dev.get("entity"):
                return self.send(404, {"error": "No such camera"})
            try:
                data, ctype = ha("GET", "/camera_proxy/" + urllib.parse.quote(dev["entity"], safe=".:_"), raw=True)
                return self.send(200, data, ctype)
            except Exception as e:
                return self.send(502, {"error": "No picture: " + repr(e)[:120]})
        if path in ("/ha", "/people"):
            if "owner" not in me[1]:
                return self.send(403, {"error": "Owner only"})
            if path == "/ha":
                try:
                    states = ha("GET", "/states")
                except Exception as e:
                    return self.send(502, {"error": "Home Assistant didn't answer: " + repr(e)[:120]})
                keep = ("switch.", "button.", "script.", "cover.", "light.", "input_boolean.", "binary_sensor.", "camera.", "sensor.")
                return self.send(200, sorted(({"id": s["entity_id"], "name": (s.get("attributes") or {}).get("friendly_name") or s["entity_id"],
                                               "unit": (s.get("attributes") or {}).get("unit_of_measurement") or ""}
                                              for s in states if s["entity_id"].startswith(keep)), key=lambda x: x["id"]))
            st, res = couch("GET", "/_users/_all_docs?include_docs=true", root=True)
            people = [{"name": r["doc"]["name"], "full": r["doc"].get("fullname") or r["doc"]["name"], "roles": r["doc"].get("roles") or []}
                      for r in (res.get("rows") or []) if r.get("doc", {}).get("type") == "user"]
            return self.send(200, people)
        self.send(404, {"error": "Not found"})

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        if path != "/press":
            return self.send(404, {"error": "Not found"})
        # only the app page itself may press (the sign-in cookie is same-site only too)
        site = self.headers.get("Sec-Fetch-Site")
        if (site and site not in ("same-origin", "none")) or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self.send(403, {"error": "Not from the app"})
        me = self.me()
        if not me:
            return
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)) or b"{}")
        except ValueError:
            return self.send(400, {"error": "Bad request"})
        dev = next((d for d in devices() if d["id"] == body.get("id")), None)
        act = body.get("act")
        if not dev or act not in ACTS.get(dev["kind"], ()):
            return self.send(400, {"error": "Unknown device or action"})
        if level(me, dev) != "use":
            return self.send(403, {"error": "Not allowed"})
        with LOCK:
            if time.time() - LAST.get(dev["id"], 0) < 1.5:
                return self.send(429, {"error": "Just pressed – wait a moment"})
            LAST[dev["id"]] = time.time()
            by = me[0]
            try:
                if dev["kind"] == "door":
                    door_act(dev, act)
                else:
                    st = load_state()
                    f = st.setdefault("fans", {}).setdefault(dev["id"], {"mode": "hand"})
                    if act == "auto":
                        f.update(mode="auto", sw_at=0)
                    else:
                        if not dev.get("sw"):
                            raise ValueError("No fan switch set")
                        ha_press(dev["sw"], act == "on")
                        f.update(mode="hand", sw_at=time.time(), seen=(act == "on"), why="")
                    save_state(st)
                devlog(dev, act, by, True)
                _LOG["at"] = 0
            except Exception as e:
                devlog(dev, act, by, False, err=repr(e))
                return self.send(502, {"error": "Didn't work: " + str(e)[:160]})
        if dev["kind"] == "fan" and act == "auto":
            threading.Thread(target=tick_now, daemon=True).start()
        self.send(200, {"ok": True})


def main():
    if not HA_TOKEN:
        log("no Home Assistant token – doors, fans and cameras won't work")
    threading.Thread(target=fan_loop, daemon=True).start()
    log("ready on port", PORT)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()


if __name__ == "__main__":
    main()
