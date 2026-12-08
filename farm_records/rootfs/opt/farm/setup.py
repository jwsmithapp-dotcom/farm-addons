"""First-start and every-start setup: system databases, the farm database, who may use it, and the users from the add-on settings."""
import json, base64, urllib.request, urllib.error
O = json.load(open("/data/options.json"))
AUTH = "Basic " + base64.b64encode(("admin:" + open("/data/admin_password").read().strip()).encode()).decode()
def call(method, path, body=None, ok=(200, 201, 202)):
    req = urllib.request.Request("http://127.0.0.1:5984" + path, method=method,
                                 data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r: return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")
for db in ("_users", "_replicator", "farm"):
    st, _ = call("PUT", "/" + db)
    if st not in (201, 202, 412): print("[farm] couldn't create", db, st)
# everyone signed in may read and write the records; owners can manage the database
call("PUT", "/farm/_security", {"admins": {"names": [], "roles": ["owner"]},
                                "members": {"names": [], "roles": ["owner", "editor", "worker", "viewer"]}})
# viewers can read but not change anything
call("PUT", "/farm/_design/rules", {"validate_doc_update":
    "function(n,o,u){if(u.roles.indexOf('_admin')>=0)return;"
    "if(u.roles.indexOf('viewer')>=0&&u.roles.indexOf('owner')<0&&u.roles.indexOf('editor')<0&&u.roles.indexOf('worker')<0)"
    "throw({forbidden:'View-only account'});"
    "if(n._id.indexOf('viewlog/')===0&&n._id!=='viewlog/'+u.name&&u.roles.indexOf('owner')<0)throw({forbidden:'Not yours'});}"})
st, cur = call("GET", "/farm/_design/rules")
# users from the add-on settings (passwords are stored hashed by the database)
for u in O.get("users", []):
    uid = "org.couchdb.user:" + u["name"]
    st, old = call("GET", "/_users/" + uid)
    doc = {"_id": uid, "name": u["name"], "type": "user", "roles": [u["role"]], "fullname": u.get("fullname") or u["name"].title(),
           "password": u["password"]}
    if st == 200:
        doc["_rev"] = old["_rev"]
    st, res = call("PUT", "/_users/" + uid, doc)
    print("[farm] user", u["name"], "ok" if st in (200, 201) else res)
