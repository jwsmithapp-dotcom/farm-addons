"""Weather station receiver.

The farm's Ecowitt gateway (GW1200, set up under "Weather Services > Customized", protocol Ecowitt)
posts its readings here about once a minute. This keeps them in the farm records:

  weather/live          the latest reading (the app's live panel)
  weather/d2026-12-11   one record per day (UTC), a row every 5 minutes: kept for good, rainfall included

Units saved: °C, %, mph (wind, as the spray code of practice uses), degrees (where the wind comes FROM),
mm and mm/h (rain), hPa, W/m² (light), UV index.  Times are UTC; the app shows UK time.
"""
import json, base64, math, os, sys, threading, time, datetime, urllib.request, urllib.error, urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler

PORT = int(os.environ.get("WEATHER_PORT", "8098"))
COUCH = os.environ.get("COUCH", "http://127.0.0.1:5984/farm")
STATE = os.environ.get("WEATHER_STATE", "/data/weather_state.json")
try:
    O = json.load(open("/data/options.json"))
except Exception:
    O = {}
PASSKEY = (O.get("weather_passkey") or "").strip()
try:
    PW = open(os.environ.get("ADMIN_PW_FILE", "/data/admin_password")).read().strip()
except Exception:
    PW = ""
AUTH = "Basic " + base64.b64encode(("admin:" + PW).encode()).decode()
COLS = ["time", "t", "rh", "ws", "wg", "wd", "rain", "rr", "sr", "uv", "p", "n"]
LOCK = threading.Lock()


def log(*a):
    print("[farm] weather:", *a, flush=True)


def couch(method, path, body=None):
    req = urllib.request.Request(COUCH + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def put_record(key, value, tries=3):
    """Save one record the same way the app does: {_id: 'collection/id', d: {...}, by, at}."""
    path = "/" + urllib.parse.quote(key, safe="")
    for _ in range(tries):
        st, cur = couch("GET", path)
        doc = {"_id": key, "d": value(cur.get("d") if st == 200 else None) if callable(value) else value,
               "by": "weather-station", "at": int(time.time() * 1000)}
        if st == 200:
            doc["_rev"] = cur["_rev"]
        st, res = couch("PUT", path, doc)
        if st in (200, 201):
            return True
        if st != 409:
            log("couldn't save", key, st, res)
            return False
    return False


def num(f, k):
    try:
        v = float(f[k])
        return v if math.isfinite(v) else None
    except (KeyError, TypeError, ValueError):
        return None


def r1(v, n=1):
    return None if v is None else round(v, n)


def convert(f):
    """Ecowitt protocol (imperial) -> metric reading."""
    F = lambda k: num(f, k)
    c = lambda x: None if x is None else (x - 32) * 5 / 9
    mm = lambda x: None if x is None else x * 25.4
    when = f.get("dateutc") or ""
    try:
        at = datetime.datetime.strptime(when, "%Y-%m-%d %H:%M:%S").replace(tzinfo=datetime.timezone.utc)
    except ValueError:
        at = datetime.datetime.now(datetime.timezone.utc)
    # a gateway clock that is badly out is ignored in favour of the server's
    now = datetime.datetime.now(datetime.timezone.utc)
    if abs((at - now).total_seconds()) > 900:
        at = now
    p = F("baromrelin")
    rain_counter, counter_kind = None, None
    for k in ("totalrainin", "yearlyrainin", "dailyrainin"):
        if F(k) is not None:
            rain_counter, counter_kind = mm(F(k)), k
            break
    batt = {k: f[k] for k in f if k.endswith("batt") or k.startswith("batt")}
    return {
        "at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "t": r1(c(F("tempf"))), "rh": r1(F("humidity"), 0),
        "ws": r1(F("windspeedmph")), "wg": r1(F("windgustmph")), "wd": r1(F("winddir"), 0),
        "rr": r1(mm(F("rainratein"))), "rd": r1(mm(F("dailyrainin"))), "re": r1(mm(F("eventrainin"))),
        "sr": r1(F("solarradiation")), "uv": r1(F("uv")), "p": r1(None if p is None else p * 33.8639),
        "tin": r1(c(F("tempinf"))), "rhin": r1(F("humidityin"), 0), "maxgust": r1(F("maxdailygust")),
        "station": f.get("stationtype") or f.get("model") or "", "batt": batt,
        "_counter": rain_counter, "_kind": counter_kind,
    }


class Store:
    """Collects readings into 5-minute rows and writes them to the day's record."""

    def __init__(self):
        self.bucket = None  # (date, "HH:MM")
        self.rows = []
        try:
            self.state = json.load(open(STATE))
        except Exception:
            self.state = {}

    def save_state(self):
        try:
            json.dump(self.state, open(STATE + ".tmp", "w"))
            os.replace(STATE + ".tmp", STATE)
        except OSError as e:
            log("couldn't keep the rain counter:", e)

    def rain_since_last(self, r):
        """Rain that fell since the last reading, from the gateway's running rain total."""
        cnt, kind = r.pop("_counter"), r.pop("_kind")
        if cnt is None:
            return None
        last = self.state.get("counter")
        self.state.update(counter=cnt, kind=kind)
        if last is None or self.state.get("lastkind", kind) != kind:
            self.state["lastkind"] = kind
            return 0.0
        self.state["lastkind"] = kind
        inc = cnt - last
        if inc < 0:  # the counter reset (midnight, new year or a gateway restart)
            inc = cnt if kind != "totalrainin" else 0.0
        return inc if inc < 100 else 0.0  # ignore a silly jump

    def add(self, r):
        rain = self.rain_since_last(r)
        at = datetime.datetime.strptime(r["at"], "%Y-%m-%dT%H:%M:%SZ")
        key = (at.strftime("%Y-%m-%d"), "%02d:%02d" % (at.hour, at.minute // 5 * 5))
        if self.bucket and key != self.bucket:
            self.flush()
        self.bucket = key
        self.rows.append(dict(r, rain=rain))
        live = {k: v for k, v in r.items() if not k.startswith("_")}
        live["rain1h"] = self.rain_last_hour(rain)
        self.save_state()
        put_record("weather/live", live)

    def rain_last_hour(self, rain):
        now = time.time()
        hist = [x for x in self.state.get("hour", []) if now - x[0] < 3600]
        if rain:
            hist.append([now, rain])
        self.state["hour"] = hist
        return round(sum(x[1] for x in hist), 1)

    def flush(self):
        if not self.bucket or not self.rows:
            self.bucket, self.rows = None, []
            return
        day, hhmm = self.bucket
        rows, self.bucket, self.rows = self.rows, None, []
        vals = lambda k: [x[k] for x in rows if x.get(k) is not None]
        avg = lambda k: (lambda v: round(sum(v) / len(v), 1) if v else None)(vals(k))
        mx = lambda k: (lambda v: max(v) if v else None)(vals(k))
        # wind direction: average of the directions, weighted by wind speed
        sx = sum((x.get("ws") or 0.1) * math.sin(math.radians(x["wd"])) for x in rows if x.get("wd") is not None)
        sy = sum((x.get("ws") or 0.1) * math.cos(math.radians(x["wd"])) for x in rows if x.get("wd") is not None)
        wd = None if sx == 0 and sy == 0 else round(math.degrees(math.atan2(sx, sy)) % 360)
        rain = vals("rain")
        row = [hhmm, avg("t"), avg("rh"), avg("ws"), mx("wg"), wd, round(sum(rain), 2) if rain else None,
               mx("rr"), avg("sr"), mx("uv"), (vals("p") or [None])[-1], len(rows)]

        def merge(cur):
            d = cur if isinstance(cur, dict) and cur.get("cols") == COLS else {"date": day, "cols": COLS, "rows": []}
            d["rows"] = [x for x in d["rows"] if x[0] != hhmm] + [row]
            d["rows"].sort(key=lambda x: x[0])
            d["rain"] = round(sum(x[6] or 0 for x in d["rows"]), 1)
            return d

        put_record("weather/d" + day, merge)


STORE = Store()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(n, 65536)).decode("utf-8", "replace")
        f = {k: v[-1] for k, v in urllib.parse.parse_qs(body).items()}
        if PASSKEY and f.get("PASSKEY") != PASSKEY:
            self.send_response(403); self.end_headers(); return
        if "tempf" not in f and "windspeedmph" not in f:
            self.send_response(400); self.end_headers(); return
        try:
            with LOCK:
                STORE.add(convert(f))
        except Exception as e:  # never stop the receiver over one bad reading
            log("problem with a reading:", repr(e))
        self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
        self.wfile.write(b"OK")

    do_GET = lambda self: (self.send_response(200), self.end_headers(), self.wfile.write(b"Farm Records weather receiver"))

    def log_message(self, *a):
        pass


def flusher():
    """Write the 5-minute row even if the station goes quiet."""
    while True:
        time.sleep(30)
        with LOCK:
            if STORE.bucket:
                day, hhmm = STORE.bucket
                end = datetime.datetime.strptime(day + " " + hhmm, "%Y-%m-%d %H:%M") + datetime.timedelta(minutes=6)
                if datetime.datetime.utcnow() > end:
                    STORE.flush()


if __name__ == "__main__":
    threading.Thread(target=flusher, daemon=True).start()
    log(f"listening on port {PORT} for the weather station")
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
