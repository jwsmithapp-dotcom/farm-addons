"""Load a data file from imports/ into the records (used by update.sh). Same shape the app saves:
{"collection/id": {...}, ...}.  A record with the same id is replaced.  {"collection/id": null} deletes it."""
import json, sys, base64, urllib.request
O = json.load(open("/data/options.json"))
AUTH = "Basic " + base64.b64encode(("admin:" + open("/data/admin_password").read().strip()).encode()).decode()
def call(method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:5984/farm" + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r: return json.loads(r.read())
recs = json.load(open(sys.argv[1], encoding="utf-8"))
keys = list(recs)
cur = {r["id"]: r["value"]["rev"] for r in call("POST", "/_all_docs", {"keys": keys})["rows"] if "value" in r and not r["value"].get("deleted")}
docs = []
for k in keys:
    if recs[k] is None:
        if k in cur: docs.append({"_id": k, "_rev": cur[k], "_deleted": True})
        continue
    d = {"_id": k, "d": recs[k], "by": "claude-import", "at": 0}
    if k in cur: d["_rev"] = cur[k]
    docs.append(d)
res = call("POST", "/_bulk_docs", {"docs": docs}) if docs else []
bad = [r for r in res if "error" in r]
print(f"[farm] {sys.argv[1]}: {len(res) - len(bad)} records loaded, {len(bad)} problems {bad[:3]}")
sys.exit(1 if bad else 0)
