"""Pesticides register (HSE) for the app's rec files and jobs.

The app asks by writing pestreg/<MAPP> {mapp, name, asked}. Once a minute this looks for new ones, reads the product's
page on the register, and saves the answer in the same record: st "ok" (n name, ai actives, k field of use, crops, lerap,
ext extensions of use, end approval end date, gb, rep replacement) or st "none" (not on the register), with at = when.
Answers over 7 days old are read again. If the register can't be reached or a page isn't understood, err is saved and
the last good answer stays with its date: nothing is ever guessed. pestreg/status says whether the register has been
reached from here (ok = last time it was); the app shows nothing from the register until it has.

  register.py                      the service
  register.py --lookup 18298 ...   print the answers and stop
"""
import base64, html, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
BASE="https://secure.pesticides.gov.uk/pestreg/"
class Odd(Exception):pass
def get(u,data=None):
    q=urllib.request.Request(u,data=urllib.parse.urlencode(data).encode() if data else None,headers={"User-Agent":"farm-records"})
    with urllib.request.urlopen(q,timeout=30) as r:return r.read().decode(r.headers.get_content_charset() or "windows-1252","replace")
txt=lambda h:re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]+>"," ",h)).replace("\xa0"," ")).strip()
def iso(d):
    m=re.fullmatch(r"(\d\d)/(\d\d)/(\d{4})",d.strip());return f"{m[3]}-{m[2]}-{m[1]}" if m else ""
def parse_list(h,mapp):
    """[(detail link, extent)] for this MAPP number; [] only when the page itself says nothing was found"""
    rows=[]
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>",h,re.S|re.I):
        a=re.search(r'href="(getfullproduct\.asp\?[^"]+)"',tr,re.I);td=[txt(x) for x in re.findall(r"<td[^>]*>(.*?)</td>",tr,re.S|re.I)]
        if a and len(td)>=3 and re.search(r"(^|\D)"+mapp+r"$",td[0]):rows.append((html.unescape(a[1]),td[1]))
    # the page has <strong>No</strong> Authorised Products..., so look at its words, not its code
    if not rows and "no authorised products were found" not in txt(h).lower():raise Odd("results page not understood")
    return rows
def parse_product(h,mapp):
    T={}
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>",h,re.S|re.I):
        td=re.findall(r"<td[^>]*>(.*?)</td>",tr,re.S|re.I)
        if len(td)==2:T.setdefault(re.sub(r"\s*(\(notes\))?\s*:$","",txt(td[0])),td[1])
    g=lambda k:txt(T.get(k,""))
    if g("MAPP (Reg.) Number")!=mapp:raise Odd("product page not understood")
    ai=[]
    for part in re.split(r"<br\s*/?>|,|;",T.get("Active Substance(s)",""),flags=re.I):
        part=txt(part)
        if not part:continue
        m=re.fullmatch(r"([\d.]+)\s*(%\s*w\s*/\s*w|g\s*/\s*l|g\s*/\s*kg|[^\s]+(?:\s*/\s*\w+)?)\s+(.+)",part)
        ai.append([m[3],float(m[1]),re.sub(r"\s","",m[2])] if m else [part,None,""])
    end=iso(g("Product Expiry Date"))
    if not ai or not end:raise Odd("actives or end date missing")
    lv=g("LERAP Category").split(" - See")[0].strip()
    ex=g("Extent of Authorisation")
    rep=re.search(r"Product\(s\):\s*(.+)$",g("Replacement Products"))
    return{"st":"ok","n":g("Product Name"),"ai":ai,"k":g("Field of Use"),"crops":g("Crops"),"lerap":lv,"ext":1 if "Extensions of Authorisation" in g("Authorisation Level") else 0,
           "end":end,"gb":"Great Britain" in ex or ex.startswith("GB"),"rep":rep[1] if rep else ""}
def lookup(mapp,fetch=get):
    rows=parse_list(fetch(BASE+"ProdList.asp",{"origin":"prodsearch","maffadjno":mapp,"resultsperpage":"20","submit_btn":"Get Results"}),mapp)
    if not rows:return{"st":"none"}
    # one number can have a GB row and an NI row with different end dates: a GB-only row beats a "GB and NI" one
    rows.sort(key=lambda r:(0 if re.fullmatch(r"GB( only)?",r[1],re.I) else 1 if "GB" in r[1] else 2))
    return parse_product(fetch(urllib.parse.urljoin(BASE,rows[0][0])),mapp)


# ---------------- records (CouchDB)
COUCH = os.environ.get("COUCH", "http://127.0.0.1:5984/farm")
EVERY = int(os.environ.get("REGISTER_EVERY", "60"))
GAP = float(os.environ.get("REGISTER_GAP", "2"))   # seconds between products, to go easy on the register
WEEK = 7 * 864e5
PROBE = "18298"                                    # looked up at the start, to show the register can be reached
try:
    PW = open(os.environ.get("ADMIN_PW_FILE", "/data/admin_password")).read().strip()
except Exception:
    PW = ""
AUTH = "Basic " + base64.b64encode(("admin:" + PW).encode()).decode()


def log(*a):
    print("[farm] register:", *a, flush=True)


def now_ms():
    return int(time.time() * 1000)


def couch(method, path, body=None):
    req = urllib.request.Request(COUCH + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def save(doc, d):
    """A clash (the record changed meanwhile) is left for the next round."""
    return couch("PUT", "/" + urllib.parse.quote(doc["_id"], safe=""), dict(doc, d=d, by="farm-server", at=now_ms()))[0] in (200, 201)


def due(d, now):
    if now - (d.get("at") or 0) < WEEK:
        return False
    # after a failure wait 5 minutes, then longer each time, at most a day
    return now - (d.get("tried") or 0) >= min(864e5, 3e5 * 2 ** min(d.get("fails") or 0, 9)) if d.get("fails") else True


def one_round(fetch=get, most=20, again=False):
    """again: try the ones that failed last time now, without waiting (when the service starts, e.g. after an update)"""
    st, res = couch("GET", "/_all_docs?include_docs=true&startkey=%22pestreg/%22&endkey=%22pestreg0%22")
    if st != 200:
        log("couldn't read the records", st)
        return 0
    docs = [r["doc"] for r in res["rows"] if isinstance(r.get("doc", {}).get("d"), dict)]
    status = next((x for x in docs if x["_id"] == "pestreg/status"), {"_id": "pestreg/status", "d": {}})
    jobs = [x for x in docs if x is not status and re.fullmatch(r"pestreg/\d{4,6}", x["_id"]) and (due(x["d"], now_ms()) or again and x["d"].get("fails"))][:most]
    if not jobs and not status["d"].get("ok") and due(status["d"], now_ms()):
        jobs = [None]                               # nothing asked for yet: just see if the register answers
    n, good, err = 0, False, ""
    for doc in jobs:
        d = dict(doc["d"]) if doc else {}
        mapp = doc["_id"].split("/")[1] if doc else PROBE
        try:
            a = lookup(mapp, fetch)
            good = True
            d = {k: d[k] for k in ("mapp", "name", "asked") if k in d}
            d.update(a, mapp=mapp, at=now_ms())
            log("MAPP", mapp, a.get("n") or "not on the register")
        except Exception as e:
            err = str(e)[:120] or repr(e)[:120]
            d.update(err=err, tried=now_ms(), fails=(d.get("fails") or 0) + 1)
            log("MAPP", mapp, "not read:", err)
        if doc:
            n += save(doc, d)
        time.sleep(GAP)
    if jobs:
        s = dict(status["d"])
        if good:
            fresh = now_ms() - (s.get("ok") or 0) > 864e5 or s.get("err")
            s = {"ok": now_ms()}
        else:
            fresh = True
            s.update(err=err, tried=now_ms(), fails=(s.get("fails") or 0) + 1)
        if fresh:
            save(status, s)
    return n


def main():
    log("ready")
    first = True
    while True:
        try:
            one_round(again=first)
            first = False
        except Exception as e:
            log("problem:", repr(e))
        time.sleep(EVERY)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--lookup"]:
        for m in sys.argv[2:]:
            print(m, json.dumps(lookup(m)))
            time.sleep(1)
    else:
        main()
