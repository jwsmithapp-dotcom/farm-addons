"""Write every record to exports/: one JSON file with everything, plus easy-to-read CSVs of the main lists."""
import json, sys, os, csv, base64, urllib.request, datetime
O = json.load(open("/data/options.json"))
AUTH = "Basic " + base64.b64encode(("admin:" + open("/data/admin_password").read().strip()).encode()).decode()
out = sys.argv[1]; os.makedirs(out, exist_ok=True)
req = urllib.request.Request("http://127.0.0.1:5984/farm/_all_docs?include_docs=true", headers={"Authorization": AUTH})
rows = json.loads(urllib.request.urlopen(req).read())["rows"]
recs = {r["id"]: r["doc"].get("d") for r in rows if not r["id"].startswith("_design/") and "d" in r["doc"]}
meta = {r["id"]: {"by": r["doc"].get("by"), "at": r["doc"].get("at")} for r in rows if "d" in r["doc"]}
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
print(f"[farm] exported {len(recs)} records")
