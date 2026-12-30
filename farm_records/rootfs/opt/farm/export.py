"""Write every record to exports/: one JSON file with everything, plus easy-to-read CSVs of the main lists."""
import json, sys, os, csv, base64, urllib.request, datetime
O = json.load(open("/data/options.json"))
AUTH = "Basic " + base64.b64encode(("admin:" + open("/data/admin_password").read().strip()).encode()).decode()
out = sys.argv[1]; os.makedirs(out, exist_ok=True)
MODE = sys.argv[2] if len(sys.argv) > 2 else "all"   # "weather" = only the hourly weather file
req = urllib.request.Request("http://127.0.0.1:5984/farm/_all_docs?include_docs=true", headers={"Authorization": AUTH})
rows = json.loads(urllib.request.urlopen(req).read())["rows"]
recs = {r["id"]: r["doc"].get("d") for r in rows if not r["id"].startswith("_design/") and "d" in r["doc"]}
meta = {r["id"]: {"by": r["doc"].get("by"), "at": r["doc"].get("at")} for r in rows if "d" in r["doc"]}
# the latest weather (live reading + the last 3 days), small enough to send every hour
wdays = sorted(k for k in recs if k.startswith("weather/d") and isinstance(recs[k], dict))[-3:]
with open(os.path.join(out, "weather-latest.json"), "w", encoding="utf-8") as f:
    json.dump({"exported": datetime.datetime.now().isoformat(timespec="minutes"),
               "records": {k: recs[k] for k in [k for k in ("weather/live", "weather/forecast") if k in recs] + wdays}},
              f, indent=1, sort_keys=True, ensure_ascii=False)
if MODE == "weather":
    print(f"[farm] weather copy: {len(wdays)} days"); sys.exit(0)
with open(os.path.join(out, "records.json"), "w", encoding="utf-8") as f:
    json.dump({"exported": datetime.datetime.now().isoformat(timespec="minutes"), "records": recs, "changed_by": meta}, f, indent=1, sort_keys=True, ensure_ascii=False)
def table(coll, cols):
    items = [v for k, v in recs.items() if k.startswith(coll + "/") and k.count("/") == 1 and isinstance(v, dict)]
    with open(os.path.join(out, coll + ".csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(cols + ["other"])
        for it in sorted(items, key=lambda x: str(x.get("date", ""))):
            w.writerow([json.dumps(it.get(c), ensure_ascii=False) if isinstance(it.get(c), (list, dict)) else it.get(c, "") for c in cols]
                       + [json.dumps({k: v for k, v in it.items() if k not in cols}, ensure_ascii=False)])
table("jobs", ["id", "type", "st", "date", "doneDate", "fields", "prods", "water", "note", "rnote"])
table("grain", ["id", "k", "date", "crop", "hy", "t", "store", "split", "buyer", "price", "ref", "con", "who", "notes"])
table("deliveries", ["id", "date", "sup", "store", "p", "mapp", "q"])
table("checks", ["id", "date", "store", "p", "counted"])
table("changes", ["id", "kind", "field", "year", "from", "to", "st", "by", "at", "why"])
# weather: every 5-minute row, and rain per day (for the water model)
days = sorted(k for k in recs if k.startswith("weather/d") and isinstance(recs[k], dict))
with open(os.path.join(out, "weather.csv"), "w", newline="", encoding="utf-8") as f, \
     open(os.path.join(out, "rain-daily.csv"), "w", newline="", encoding="utf-8") as g:
    w = csv.writer(f); w.writerow(["date_utc", "time_utc", "temp_c", "humidity_pc", "wind_mph", "gust_mph", "wind_from_deg",
                                   "rain_mm", "rain_rate_mm_h", "light_w_m2", "uv", "pressure_hpa", "readings"])
    r = csv.writer(g); r.writerow(["date_utc", "rain_mm", "rows"])
    for k in days:
        d = recs[k]
        for row in d.get("rows", []):
            w.writerow([d.get("date")] + ["" if v is None else v for v in row])
        r.writerow([d.get("date"), d.get("rain"), len(d.get("rows", []))])
# satellite NDVI: one row per field per picture date (the pictures themselves stay in records.json)
with open(os.path.join(out, "ndvi.csv"), "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f); w.writerow(["date", "field", "ndvi", "source"])
    for k in sorted((k for k in recs if k.startswith(("sat/d", "landsat/d")) and isinstance(recs[k], dict)), key=lambda k: (k.split("/")[1], k)):
        for fld, v in sorted((recs[k].get("m") or {}).items()):
            w.writerow([recs[k].get("date"), fld, v, "Landsat 30 m" if k.startswith("landsat") else "Sentinel-2 10 m"])
print(f"[farm] exported {len(recs)} records")
