"""Weather station reader.

The farm's Ecowitt gateway (GW1200) already sends its readings to Home Assistant's own Ecowitt integration
(the gateway has only one custom upload slot, so it stays pointed at Home Assistant). This add-on reads those
sensors from Home Assistant about once a minute and keeps them in the farm records:

  weather/live          the latest reading (the app's live panel)
  weather/d2026-12-11   one record per day (UTC), a row every 5 minutes: kept for good, rainfall included
  weather/forecast      the forecast Home Assistant already has (Met Office if that integration is set up,
                        otherwise Met.no), read every 30 minutes: hourly for ~3 days and daily for ~7

Units saved: °C, %, mph (wind, as the spray code of practice uses), degrees (where the wind comes FROM),
mm and mm/h (rain), hPa, W/m² (light), UV index – whatever units Home Assistant shows them in.
Times are UTC; the app shows UK time.
"""
import json, base64, math, os, sys, threading, time, datetime, urllib.request, urllib.error, urllib.parse
import re

HA = os.environ.get("HA_API", "http://supervisor/core/api")
HA_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")
EVERY = int(os.environ.get("WEATHER_EVERY", "60"))
COUCH = os.environ.get("COUCH", "http://127.0.0.1:5984/farm")
STATE = os.environ.get("WEATHER_STATE", "/data/weather_state.json")
try:
    O = json.load(open("/data/options.json"))
except Exception:
    O = {}
# optional: pin a reading to a named Home Assistant sensor, e.g. "ws=sensor.gw1200a_wind_speed"
OVERRIDE = dict(x.split("=", 1) for x in (O.get("weather_sensors") or []) if "=" in x)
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


# ---- reading the sensors from Home Assistant
def ha(method, path, body=None):
    req = urllib.request.Request(HA + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + HA_TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


# which Ecowitt sensor is which (the integration names them "<station> wind speed", "<station> daily rain" …)
WANT = [
    ("ws", r"wind_speed$"), ("wg", r"wind_gust$"), ("wd", r"wind_direction$"), ("maxgust", r"max(imum)?_daily_gust$"),
    ("t", r"outdoor_temperature$"), ("t", r"temperature$"), ("rh", r"outdoor_humidity$"), ("rh", r"humidity$"),
    ("rr", r"rain_rate$"), ("rd", r"daily_rain$"), ("re", r"event_rain$"),
    ("total", r"total_rain$"), ("yearly", r"yearly_rain$"),
    ("p", r"relative_pressure$"), ("pabs", r"absolute_pressure$"),
    ("sr", r"solar_radiation$"), ("uv", r"uv(_index)?$"),
    ("tin", r"indoor_temperature$"), ("rhin", r"indoor_humidity$"),
]


def ecowitt_ids():
    """The sensors that belong to Home Assistant's Ecowitt integration (all sensors if that can't be asked)."""
    try:
        out = ha("POST", "/template", {"template": "{{ integration_entities('ecowitt') | list | tojson }}"})
        ids = json.loads(out) if isinstance(out, str) else out
        if isinstance(ids, list) and ids:
            return set(ids)
    except Exception as e:
        log("couldn't ask Home Assistant for the Ecowitt sensors, looking at all of them:", repr(e))
    return None


def pick(states, ids):
    """Map each reading to one Home Assistant sensor."""
    by = {s["entity_id"]: s for s in states if s["entity_id"].startswith("sensor.")}
    found = {}
    for key, ent in OVERRIDE.items():
        if ent in by:
            found[key] = by[ent]
    cand = [s for e, s in sorted(by.items()) if ids is None or e in ids]
    # keep to the station's own sensors (e.g. sensor.gw1200a_…), so a thermostat's humidity or the air con's
    # outside temperature can never be picked up by mistake
    ws = found.get("ws") or next((s for s in cand if s["entity_id"].endswith("_wind_speed")), None)
    if ws:
        pre = ws["entity_id"][: -len("wind_speed")]
        cand = [s for s in cand if s["entity_id"].startswith(pre)]
    for key, pat in WANT:
        if key in found:
            continue
        for s in cand:
            obj = s["entity_id"].split(".", 1)[1]
            if key == "rh" and "indoor" in obj:
                continue
            if key == "t" and ("indoor" in obj or "dew" in obj or "feels" in obj or "heat" in obj or "chill" in obj):
                continue
            if re.search(pat, obj):
                found[key] = s
                break
    found["batt"] = [s for s in cand if "battery" in s["entity_id"]]
    return found


def val(s):
    if not s or s.get("state") in (None, "", "unknown", "unavailable"):
        return None
    try:
        v = float(s["state"])
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def unit(s):
    return ((s or {}).get("attributes") or {}).get("unit_of_measurement") or ""


def to_mph(s):
    v, u = val(s), unit(s).lower().replace(" ", "")
    if v is None:
        return None
    return v * {"mph": 1, "km/h": 0.621371, "kmh": 0.621371, "m/s": 2.236936, "kn": 1.150779, "kt": 1.150779, "ft/s": 0.681818}.get(u, 1)


def to_c(s):
    v, u = val(s), unit(s)
    if v is None:
        return None
    return (v - 32) * 5 / 9 if "F" in u else v


def to_mm(s):
    v, u = val(s), unit(s).lower().replace(" ", "")
    if v is None:
        return None
    return v * (25.4 if u.startswith("in") else 10 if u.startswith("cm") else 1)


def to_hpa(s):
    v, u = val(s), unit(s).lower().replace(" ", "")
    if v is None:
        return None
    return v * {"hpa": 1, "mbar": 1, "inhg": 33.8639, "kpa": 10, "pa": 0.01, "mmhg": 1.33322, "psi": 68.9476}.get(u, 1)


def reading(m):
    """Home Assistant sensors -> one metric reading, or None if nothing has changed since last time."""
    if "ws" not in m and "t" not in m:
        return None
    stamp = max((s.get("last_updated") or "") for k, s in m.items() if k != "batt")
    now = datetime.datetime.now(datetime.timezone.utc)
    rain_counter, kind = None, None
    for k in ("total", "yearly", "rd"):
        if val(m.get(k)) is not None:
            rain_counter, kind = to_mm(m[k]), k
            break
    p = m.get("p") or m.get("pabs")
    return stamp, {
        "at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "t": r1(to_c(m.get("t"))), "rh": r1(val(m.get("rh")), 0),
        "ws": r1(to_mph(m.get("ws"))), "wg": r1(to_mph(m.get("wg"))), "wd": r1(val(m.get("wd")), 0),
        "rr": r1(to_mm(m.get("rr"))), "rd": r1(to_mm(m.get("rd"))), "re": r1(to_mm(m.get("re"))),
        "sr": r1(val(m.get("sr"))), "uv": r1(val(m.get("uv"))), "p": r1(to_hpa(p)),
        "tin": r1(to_c(m.get("tin"))), "rhin": r1(val(m.get("rhin")), 0), "maxgust": r1(to_mph(m.get("maxgust"))),
        "station": "Home Assistant (Ecowitt)",
        "batt": {s["entity_id"].split(".", 1)[1]: s.get("state") for s in m.get("batt", [])},
        "_counter": rain_counter, "_kind": kind,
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
            inc = cnt if kind != "total" else 0.0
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


def poll():
    """Read the sensors once a minute; find them again every hour in case they were renamed."""
    ids, mapped_at, last, warned = None, 0, None, 0
    while True:
        try:
            if time.time() - mapped_at > 3600:
                ids, mapped_at = ecowitt_ids(), time.time()
            m = pick(ha("GET", "/states"), ids)
            if time.time() - mapped_at < EVERY + 5:
                log("using " + ", ".join(f"{k}={s['entity_id']}" for k, s in sorted(m.items()) if k != "batt"))
            got = reading(m)
            if got is None:
                if time.time() - warned > 3600:
                    log("no Ecowitt wind or temperature sensor found in Home Assistant yet")
                    warned = time.time()
            elif got[0] != last:
                last = got[0]
                with LOCK:
                    STORE.add(got[1])
        except Exception as e:  # Home Assistant restarting, network blip … try again next minute
            if time.time() - warned > 600:
                log("couldn't read Home Assistant:", repr(e))
                warned = time.time()
        time.sleep(EVERY)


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


# ---- the forecast: whatever Home Assistant's own weather integrations already give it
FC_EVERY = int(os.environ.get("FORECAST_EVERY", "1800"))
# optional: pin the forecast to one Home Assistant weather entity, e.g. "weather.met_office_home"
FC_ENTITY = (O.get("weather_forecast") or "").strip()
FC_PREF = [("metoffice", "Met Office"), ("met", "Met.no"), ("openweathermap", "OpenWeatherMap"), ("pirateweather", "Pirate Weather")]


def integ_entities(name):
    try:
        out = ha("POST", "/template", {"template": "{{ integration_entities('%s') | select('match', 'weather.') | list | tojson }}" % name})
        ids = json.loads(out) if isinstance(out, str) else out
        return ids if isinstance(ids, list) else []
    except Exception:
        return []


def forecast_entity(states):
    """Met Office first (it's the UK's own model), then Met.no, then any other weather entity."""
    have = [s["entity_id"] for s in states if s["entity_id"].startswith("weather.")]
    found = []
    for name, label in FC_PREF:
        for e in integ_entities(name):
            if e in have:
                found.append((e, label))
    for e in have:
        if e not in [f[0] for f in found]:
            found.append((e, "Home Assistant"))
    if FC_ENTITY:
        pin = [f for f in found if f[0] == FC_ENTITY] or [(FC_ENTITY, "Home Assistant")]
        return pin[0], found
    return (found[0] if found else None), found


def ms_of(s):
    try:
        return int(datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return None


def fc_rows(fc, a):
    """Home Assistant forecast entries -> [ms, condition, °C, °C low, rain mm, rain %, wind mph, gust mph, from °, %RH, UV]."""
    wu = (a.get("wind_speed_unit") or "km/h").lower().replace(" ", "")
    wf = {"mph": 1, "km/h": 0.621371, "kmh": 0.621371, "m/s": 2.236936, "kn": 1.150779, "kt": 1.150779, "ft/s": 0.681818}.get(wu, 0.621371)
    tf = (lambda v: (v - 32) * 5 / 9) if "F" in (a.get("temperature_unit") or "") else (lambda v: v)
    pf = 25.4 if (a.get("precipitation_unit") or "mm").lower().startswith("in") else 1
    n = lambda x: x if isinstance(x, (int, float)) and math.isfinite(x) else None
    out = []
    for e in fc or []:
        ms = ms_of(e.get("datetime"))
        if ms is None:
            continue
        t, tl, pr = n(e.get("temperature")), n(e.get("templow")), n(e.get("precipitation"))
        ws, wg = n(e.get("wind_speed")), n(e.get("wind_gust_speed"))
        out.append([ms, e.get("condition"), r1(None if t is None else tf(t)), r1(None if tl is None else tf(tl)),
                    r1(None if pr is None else pr * pf), n(e.get("precipitation_probability")),
                    r1(None if ws is None else ws * wf), r1(None if wg is None else wg * wf),
                    n(e.get("wind_bearing")), n(e.get("humidity")), n(e.get("uv_index"))])
    return out


def get_fc(ent, kind):
    try:
        out = ha("POST", "/services/weather/get_forecasts?return_response", {"entity_id": ent, "type": kind})
        return ((out.get("service_response") or {}).get(ent) or {}).get("forecast") or []
    except Exception:
        return []


def forecaster():
    """Copy Home Assistant's forecast into the records every 30 minutes (Home Assistant itself keeps to the
    Met Office's free daily allowance; this only asks Home Assistant, never the Met Office)."""
    warned = 0
    while True:
        try:
            states = ha("GET", "/states")
            pick_, found = forecast_entity(states)
            if not pick_:
                if time.time() - warned > 21600:
                    log("no weather forecast in Home Assistant yet (add the Met Office or Met.no integration)")
                    warned = time.time()
            else:
                ent, src = pick_
                st = next((s for s in states if s["entity_id"] == ent), {})
                a = st.get("attributes") or {}
                hourly, daily = fc_rows(get_fc(ent, "hourly"), a), fc_rows(get_fc(ent, "daily"), a)
                if not hourly and not daily:
                    raise RuntimeError("the forecast from " + ent + " came back empty")
                put_record("weather/forecast", {
                    "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "src": src, "entity": ent, "name": a.get("friendly_name") or ent,
                    "cols": ["ms", "cond", "t", "tlow", "rain", "pop", "ws", "wg", "wd", "rh", "uv"],
                    "hourly": hourly[:72], "daily": daily[:8],
                    "others": [{"entity": e, "src": l} for e, l in found if e != ent]})
        except Exception as e:
            if time.time() - warned > 3600:
                log("couldn't copy the forecast:", repr(e))
                warned = time.time()
        time.sleep(FC_EVERY)


if __name__ == "__main__":
    if not HA_TOKEN:
        log("no Home Assistant access (homeassistant_api) – weather not read")
        while True:
            time.sleep(86400)
    threading.Thread(target=flusher, daemon=True).start()
    threading.Thread(target=forecaster, daemon=True).start()
    log("reading the weather station from Home Assistant every", EVERY, "seconds")
    poll()
