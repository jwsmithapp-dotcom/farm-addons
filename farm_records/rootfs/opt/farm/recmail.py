"""Rec mailbox: brings Gatekeeper rec files that arrive by email into the app, with nobody having to load them.

Every 5 minutes this looks in the mailbox set in the add-on's settings (use one kept only for recs). Each new
Gatekeeper .xml is saved as recin/<id> {st "new", file, from, subject, sent, got, xml}; the app's Jobs page shows it,
matches it and waits for a person to send the job out. An email with a PDF but no .xml is saved without xml, so the app
can say one came. Nothing here makes a job, answers an email, or changes anything in the mailbox (it is opened
read-only). The same file is never brought in twice. recin/status says when the mailbox was last read, or what's wrong.

  recmail.py          the service
  recmail.py --once   one look, then stop
"""
import base64, email, email.policy, email.utils, hashlib, imaplib, json, os, re, sys, time, datetime
import urllib.error, urllib.parse, urllib.request

COUCH = os.environ.get("COUCH", "http://127.0.0.1:5984/farm")
STATE = os.environ.get("RECMAIL_STATE", "/data/recmail_state.json")
OPTIONS = os.environ.get("OPTIONS", "/data/options.json")
EVERY = int(os.environ.get("RECMAIL_EVERY", "300"))
DAYS = 14                 # how far back to look
MOST = 25_000_000         # bytes: bigger emails are left alone
XMLMOST = 3_000_000
try:
    PW = open(os.environ.get("ADMIN_PW_FILE", "/data/admin_password")).read().strip()
except Exception:
    PW = ""
AUTH = "Basic " + base64.b64encode(("admin:" + PW).encode()).decode()


def log(*a):
    print("[farm] rec mailbox:", *a, flush=True)


def now_ms():
    return int(time.time() * 1000)


def options():
    try:
        o = json.load(open(OPTIONS))
    except Exception:
        o = {}
    return {"user": (o.get("rec_mailbox") or "").strip(), "pw": re.sub(r"\s", "", o.get("rec_mailbox_password") or ""),
            "host": (o.get("rec_mailbox_server") or "imap.gmail.com").strip(),
            "from": [x.strip().lower() for x in (o.get("rec_senders") or []) if x.strip()]}


def couch(method, path, body=None):
    req = urllib.request.Request(COUCH + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def add(key, d):
    """Save a new record; one that is already there, dealt with or not, is left alone."""
    st, res = couch("PUT", "/" + urllib.parse.quote(key, safe=""), {"_id": key, "d": d, "by": "farm-server", "at": now_ms()})
    if st not in (200, 201, 409):
        raise RuntimeError("couldn't save %s (%s)" % (key, st))
    return st != 409


def status(**kw):
    path = "/" + urllib.parse.quote("recin/status", safe="")
    st, cur = couch("GET", path)
    old = cur.get("d") or {} if st == 200 else {}
    d = {"ok": old.get("ok"), **kw}
    # a good look is only written once an hour, so phones aren't kept busy
    if "err" not in d and "err" not in old and d.get("ok") and now_ms() - (old.get("ok") or 0) < 36e5:
        return
    doc = {"_id": "recin/status", "d": {k: v for k, v in d.items() if v is not None}, "by": "farm-server", "at": now_ms()}
    if st == 200:
        doc["_rev"] = cur["_rev"]
    couch("PUT", path, doc)


def text(b):
    if b[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    return b.decode("utf-8-sig", "replace")


def is_rec(t):
    return "<NewDataSet" in t[:3000] and "Gatekeeper" in t[:6000] and "<Plan>" in t


def read(raw):
    """(from, subject, sent ms, message key, [(file name, xml)], [pdf names]) of one email, forwarded ones included."""
    m = email.message_from_bytes(raw, policy=email.policy.default)
    xmls, pdfs = [], []
    for p in m.walk():
        if p.is_multipart():
            continue
        name = str(p.get_filename() or "").replace("\r", "").replace("\n", "")
        low, ct = name.lower(), p.get_content_type()
        if low.endswith(".xml") or ct in ("text/xml", "application/xml"):
            b = p.get_payload(decode=True) or b""
            t = text(b) if len(b) <= XMLMOST else ""
            if is_rec(t):
                xmls.append((name[:150] or "rec.xml", t))
        elif low.endswith(".pdf"):
            pdfs.append(name[:150])
    try:
        sent = int(email.utils.parsedate_to_datetime(str(m["Date"])).timestamp() * 1000)
    except Exception:
        sent = now_ms()
    sender = email.utils.parseaddr(str(m["From"] or ""))[1].lower()
    mid = str(m["Message-ID"] or "") or hashlib.sha1(raw).hexdigest()
    return sender, str(m["Subject"] or "")[:200], sent, mid, xmls, pdfs


def take(raw, allowed):
    """Bring one email in. Returns how many new records it made."""
    sender, subject, sent, mid, xmls, pdfs = read(raw)
    if allowed and sender not in allowed:
        log("left alone, not on the list of senders")
        return 0
    base = {"st": "new", "from": sender, "subject": subject, "sent": sent, "got": now_ms()}
    n = 0
    for name, x in xmls:
        n += add("recin/x" + hashlib.sha1(x.strip().encode()).hexdigest()[:16], dict(base, file=name, xml=x))
    if not xmls and pdfs:
        n += add("recin/p" + hashlib.sha1(mid.encode()).hexdigest()[:16], dict(base, file=pdfs[0]))
    return n


def look(o, imap=imaplib.IMAP4_SSL):
    try:
        S = json.load(open(STATE))
    except Exception:
        S = {}
    box = imap(o["host"], 993, timeout=60)
    try:
        box.login(o["user"], o["pw"])
        ok, _ = box.select("INBOX", readonly=True)
        if ok != "OK":
            raise RuntimeError("couldn't open the inbox")
        v = (box.response("UIDVALIDITY")[1] or [b""])[0]
        v = v.decode() if isinstance(v, bytes) else str(v)
        key = o["user"] + "|" + v
        done = set(S.get("done", [])) if S.get("key") == key else set()
        d = datetime.date.today() - datetime.timedelta(days=DAYS)
        since = "%d-%s-%d" % (d.day, "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()[d.month - 1], d.year)
        uids = [u.decode() for u in (box.uid("SEARCH", None, "SINCE", since)[1][0] or b"").split()]
        n = 0
        for u in uids:
            if u in done:
                continue
            r = box.uid("FETCH", u, "(RFC822.SIZE)")[1]
            m = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(x if isinstance(x, bytes) else x[0] for x in r if x))
            if m and int(m[1]) > MOST:
                log("an email was too big to read")
            else:
                r = box.uid("FETCH", u, "(BODY.PEEK[])")[1]
                raw = next((x[1] for x in r if isinstance(x, tuple)), None)
                if raw is None:
                    continue                     # try again next time
                try:
                    k = take(raw, o["from"])
                except (RuntimeError, OSError):
                    raise                        # records not reachable: next time
                except Exception as e:
                    log("couldn't read an email:", repr(e)[:120])
                    k = 0
                n += k
            done.add(u)
            with open(STATE + ".tmp", "w") as f:
                json.dump({"key": key, "done": sorted(done & set(uids))}, f)
            os.replace(STATE + ".tmp", STATE)
        return n
    finally:
        try:
            box.logout()
        except Exception:
            pass


def one(imap=imaplib.IMAP4_SSL):
    o = options()
    if not o["user"] or not o["pw"]:
        return None
    try:
        n = look(o, imap)
        if n:
            log(n, "new")
        status(ok=now_ms())
        return n
    except imaplib.IMAP4.error as e:
        log("sign-in or mailbox problem:", str(e)[:150])
        status(err="Mailbox sign-in refused" if "auth" in str(e).lower() or "credential" in str(e).lower() or "login" in str(e).lower() else "Mailbox problem", tried=now_ms())
    except Exception as e:
        log("couldn't read the mailbox:", repr(e)[:150])
        status(err="Couldn't reach the mailbox", tried=now_ms())
    return -1


def main():
    if not options()["user"]:
        log("no mailbox set, nothing to do")
    while True:
        try:
            r = one()
        except Exception as e:
            log("problem:", repr(e)[:150])
            r = -1
        # after a failure wait longer, so a wrong password isn't tried over and over
        time.sleep(EVERY * (6 if r == -1 else 1))


if __name__ == "__main__":
    if "--once" in sys.argv:
        print(one())
    else:
        main()
