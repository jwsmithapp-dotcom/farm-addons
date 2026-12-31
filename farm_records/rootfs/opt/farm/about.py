"""Writes /data/www/about.json for the app's About page: the version that's live, the add-on version and the last few updates.
Usage: about.py <commit that main is at>. Run by update.sh after every check; asks GitHub only when something has changed."""
import json, os, re, sys, urllib.request
WWW = os.environ.get("FARM_WWW", "/data/www")
OUT = WWW + "/about.json"
def read(path):
    try: return open(path, encoding="utf-8").read()
    except OSError: return ""
def addon_version():
    v = read(os.environ.get("FARM_VERSION", "/opt/farm/version")).strip()
    if v or not os.environ.get("SUPERVISOR_TOKEN"): return v
    try:
        req = urllib.request.Request("http://supervisor/addons/self/info", headers={"Authorization": "Bearer " + os.environ["SUPERVISOR_TOKEN"]})
        return json.load(urllib.request.urlopen(req, timeout=10))["data"]["version"]
    except Exception: return ""
def news(o, n=8):
    """The titles of the last merged pull requests, newest first."""
    req = urllib.request.Request("https://api.github.com/repos/%s/commits?sha=%s&per_page=100" % (o["github_repo"], o["github_branch"]),
                                 headers={"Authorization": "Bearer " + o["github_token"], "Accept": "application/vnd.github+json", "User-Agent": "farm-records"})
    out = []
    for c in json.load(urllib.request.urlopen(req, timeout=30)):
        lines = [x.strip() for x in c["commit"]["message"].split("\n") if x.strip()]
        if not lines: continue
        if re.match(r"Merge pull request #\d+ ", lines[0]) and len(lines) > 1: t = lines[1]
        elif re.search(r" \(#\d+\)$", lines[0]): t = re.sub(r" \(#\d+\)$", "", lines[0])
        else: continue
        out.append({"at": c["commit"]["committer"]["date"], "t": re.sub(r"\s*\([^)]*\bPR \d+[^)]*\)", "", t)})
    return out[:n]
def main():
    try: old = json.loads(read(OUT) or "{}")
    except ValueError: old = {}
    m = re.search(r'name="app-version" content="([0-9a-f]{7,}) ([^"]+)"', read(WWW + "/index.html"))
    new = {"sha": m.group(1) if m else "", "at": m.group(2) if m else "", "addon": addon_version(), "for": old.get("for", ""), "news": old.get("news", [])}
    failed = None
    if new["for"] != sys.argv[1]:
        try: new["news"], new["for"] = news(json.load(open(os.environ.get("FARM_OPTIONS", "/data/options.json")))), sys.argv[1]
        except Exception as e: failed = e   # the version still gets written
    if new != old:
        with open(OUT + ".new", "w", encoding="utf-8") as f: json.dump(new, f, ensure_ascii=False)
        os.replace(OUT + ".new", OUT)
    if failed:
        print("[farm] couldn't read the list of updates from GitHub:", type(failed).__name__, getattr(failed, "code", "")); sys.exit(1)
main()
