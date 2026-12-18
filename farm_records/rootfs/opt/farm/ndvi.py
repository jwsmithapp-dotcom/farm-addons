"""Satellite crop cover (NDVI) for the Map tab, fetched by the farm server itself – no account, no Claude.

Every night this looks for new Sentinel-2 pictures of the farm (free Copernicus data, served by Element 84 Earth
Search on AWS – the same source the background imagery uses), masks out cloud and cloud shadow, works out NDVI on
the map's own 10 m grid and saves one record per picture date:

  sat/d2026-12-13  {date, scenes, blocks: {Standon: {png, rg, clear}, ...}, m: {field: NDVI}, at}

png    is the block's fields' NDVI in the app's NDVI colours (cloudy parts and land outside the fields see-through)
v      is the same as a grey picture of the NDVI itself (0 = nothing, 1..251 = NDVI 0.00..1.00) for the app's own colouring
rg     is where it sits on the map (metres from the map's origin, as the app's own pictures)
clear  is the share of the block's field area the satellite could see
m      is each field's average NDVI, only for fields at least 80% clear

Dates where no field could be seen are remembered in /data/ndvi_state.json and not fetched again.
Field outlines come from the app itself (MAPG in index.html) plus any outline changed in Settings › Fields.
Contains modified Copernicus Sentinel data.

Usage: python3 ndvi.py              (normal nightly run)
       python3 ndvi.py --since 2026-11-01 --out DIR --items URL...   (testing: write files instead of records)
"""
import json, base64, io, os, sys, time, datetime, urllib.request, urllib.error, urllib.parse
import numpy as np
import rasterio
from rasterio.vrt import WarpedVRT
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from rasterio import features
from PIL import Image

E0, N0 = 520000, 220000              # the app's map origin (British National Grid)
PX = 10                              # metres per pixel, as the old MySOYL pictures
FIRST = "2026-11-14"                 # the built-in MySOYL copy ends on 13 Nov 2026
LOOKBACK = 21                        # days checked each night (pictures can arrive a few days late)
MIN_FIELD_CLEAR = 0.8                # a field's average is kept only if this much of it is clear
BAD_SCL = [0, 1, 3, 8, 9, 10, 11]    # no data, saturated, cloud shadow, cloud (medium, high), cirrus, snow
STAC = "https://earth-search.aws.element84.com/v1/search"
APP = os.environ.get("APP_DIR", "/data/www")
COUCH = os.environ.get("COUCH", "http://127.0.0.1:5984/farm")
STATE = os.environ.get("NDVI_STATE", "/data/ndvi_state.json")
GDAL_ENV = dict(AWS_NO_SIGN_REQUEST="YES", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif", GDAL_HTTP_MULTIRANGE="YES", GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES")


def log(*a):
    print("[farm] satellite:", *a, flush=True)


def auth():
    try:
        pw = open(os.environ.get("ADMIN_PW_FILE", "/data/admin_password")).read().strip()
    except Exception:
        pw = ""
    return "Basic " + base64.b64encode(("admin:" + pw).encode()).decode()


def couch(method, path, body=None):
    req = urllib.request.Request(COUCH + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": auth(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def put_record(key, value):
    """Save one record the same way the app does: {_id: 'collection/id', d: {...}, by, at}."""
    path = "/" + urllib.parse.quote(key, safe="")
    st, cur = couch("GET", path)
    doc = {"_id": key, "d": value, "by": "farm-server", "at": int(time.time() * 1000)}
    if st == 200:
        doc["_rev"] = cur["_rev"]
    st, res = couch("PUT", path, doc)
    if st not in (200, 201):
        raise RuntimeError(f"couldn't save {key}: {st} {res}")


def app_json(fname, marker):
    s = open(os.path.join(APP, fname), encoding="utf-8").read()
    i = s.index(marker) + len(marker)
    return json.JSONDecoder().raw_decode(s[i:])[0]


def load_map():
    """Blocks (map bounds) and field outlines, as the app draws them."""
    mapg = app_json("index.html", "const MAPG=")
    ramp = app_json("sat.js", "window.SATG=")["ramp"]["NDVI"]
    fields = {}
    for sh in mapg["s"]:
        if sh.get("k") != "field" or not sh.get("n"):
            continue
        p = sh["p"]
        fields[sh["n"]] = {"b": sh.get("b"), "p": json.loads(p) if isinstance(p, str) else p}
    # outlines redrawn in Settings › Fields (settings/fields .shapes) win over the built-in ones
    try:
        st, doc = couch("GET", "/" + urllib.parse.quote("settings/fields", safe=""))
        for n, v in ((doc.get("d") or {}).get("shapes") or {}).items() if st == 200 else []:
            if v and isinstance(v.get("p"), list) and v["p"]:
                fields.setdefault(n, {"b": v.get("b")})["p"] = v["p"]
    except Exception as e:
        log("couldn't read field outlines from Settings, using the built-in ones:", e)
    blocks = {b: [g[0] - 12, g[1] - 12, g[2] + 12, g[3] + 12] for b, g in mapg["b"].items()}
    for n, f in fields.items():           # a field added in Settings has no block: find the block it sits in
        if not f.get("b") or f["b"] not in blocks:
            x, y = f["p"][0][0][0], f["p"][0][0][1]
            f["b"] = next((b for b, g in blocks.items() if g[0] <= x <= g[2] and g[1] <= y <= g[3]), None)
    return blocks, fields, ramp


def wgs84_bbox(blocks):
    from rasterio.warp import transform_bounds
    xs = [g[0] for g in blocks.values()] + [g[2] for g in blocks.values()]
    ys = [g[1] for g in blocks.values()] + [g[3] for g in blocks.values()]
    return list(transform_bounds("EPSG:27700", "EPSG:4326", E0 + min(xs), N0 + min(ys), E0 + max(xs), N0 + max(ys)))


def find_items(bbox, since, until):
    items, nxt = [], {"collections": ["sentinel-2-l2a"], "bbox": bbox, "limit": 100,
                      "datetime": f"{since}T00:00:00Z/{until}T23:59:59Z", "query": {"eo:cloud_cover": {"lt": 95}}}
    while nxt:
        r = urllib.request.Request(STAC, data=json.dumps(nxt).encode(), headers={"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(r, timeout=90).read())
        items += d["features"]
        nxt = next((l.get("body") for l in d.get("links", []) if l.get("rel") == "next" and l.get("body")), None)
    return items


def grid(b):
    w, h = int(round((b[2] - b[0]) / PX)), int(round((b[3] - b[1]) / PX))
    return from_origin(E0 + b[0], N0 + b[3], PX, PX), w, h


def read(href, b, resampling):
    tr, w, h = grid(b)
    with rasterio.open(href) as src:
        with WarpedVRT(src, crs="EPSG:27700", transform=tr, width=w, height=h, resampling=resampling, nodata=0) as v:
            return v.read(1)


def band(item, key, b):
    a = item["assets"][key]
    rb = (a.get("raster:bands") or [{}])[0]
    dn = read(a["href"], b, Resampling.bilinear).astype(np.float32)
    ok = dn > 0
    # Earth Search has usually taken the -0.1 offset off already (earthsearch:boa_offset_applied); don't take it twice
    off = 0.0 if item["properties"].get("earthsearch:boa_offset_applied") else rb.get("offset", 0.0)
    refl = dn * rb.get("scale", 0.0001) + off
    return refl, ok


def colour_png(ndvi, clear, ramp):
    """NDVI -> palette PNG in the app's colours; index 0 = see-through (cloud, no data)."""
    idx = np.zeros(ndvi.shape, np.uint8)
    lo = -9.0
    for i, (top, _) in enumerate(ramp):
        idx[clear & (ndvi >= lo) & (ndvi < top)] = i + 1
        lo = top
    pal = [0, 0, 0]
    for _, c in ramp:
        pal += [int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)]
    im = Image.fromarray(idx, "P")
    im.putpalette(pal + [0] * (768 - len(pal)))
    buf = io.BytesIO()
    im.save(buf, "PNG", transparency=0, optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def raw_png(ndvi, clear):
    """NDVI as a grey PNG so the app can colour it itself (e.g. stretched to the crop): 0 = none, 1..251 = NDVI 0.00..1.00."""
    v = np.where(clear, np.clip(np.round(ndvi * 250), 0, 250) + 1, 0).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(v, "L").save(buf, "PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode()


def masks(fields, block, b):
    tr, w, h = grid(b)
    out = {}
    for n, f in fields.items():
        if f.get("b") != block:
            continue
        geom = {"type": "MultiPolygon" if isinstance(f["p"][0][0][0], list) else "Polygon",
                "coordinates": [[[(E0 + x, N0 + y) for x, y in ring] for ring in poly] for poly in f["p"]]
                if isinstance(f["p"][0][0][0], list) else [[(E0 + x, N0 + y) for x, y in ring] for ring in f["p"]]}
        m = features.rasterize([(geom, 1)], out_shape=(h, w), transform=tr, fill=0, all_touched=False, dtype="uint8").astype(bool)
        if m.any():
            out[n] = m
    return out


def do_date(date, its, blocks, fields, ramp):
    rec = {"date": date, "src": "Sentinel-2, farm server", "scenes": sorted({i["id"] for i in its}), "blocks": {}, "m": {}}
    for block, b in blocks.items():
        fm = masks(fields, block, b)
        if not fm:
            continue
        allf = np.any(np.stack(list(fm.values())), 0)
        best = None
        for it in its:                       # a block can sit on either of two satellite tiles: use the one that covers it
            try:
                scl = read(it["assets"]["scl"]["href"], b, Resampling.nearest)
            except Exception as e:
                log(f"{it['id']}: {e}"); continue
            cover = (scl[allf] > 0).mean()
            if best is None or cover > best[0]:
                best = (cover, it, scl)
            if cover > 0.99:
                break
        if not best or best[0] < 0.5:
            continue
        _, it, scl = best
        clear = ~np.isin(scl, BAD_SCL)
        if not clear[allf].any():
            continue
        red, okr = band(it, "red", b)
        nir, okn = band(it, "nir", b)
        clear &= okr & okn
        ndvi = (nir - red) / np.maximum(nir + red, 1e-4)
        share = float(clear[allf].mean())
        if share < 0.02:
            continue
        for n, m in fm.items():
            c = clear & m
            if c.sum() >= MIN_FIELD_CLEAR * m.sum():
                rec["m"][n] = round(float(ndvi[c].mean()), 3)
        rec["blocks"][block] = {"png": colour_png(ndvi, clear & allf, ramp), "v": raw_png(ndvi, clear & allf), "rg": b, "clear": round(share, 3), "scene": it["id"]}
    return rec


def main():
    args = sys.argv[1:]
    since = args[args.index("--since") + 1] if "--since" in args else None
    outdir = args[args.index("--out") + 1] if "--out" in args else None
    test_items = args[args.index("--items") + 1:] if "--items" in args else None
    blocks, fields, ramp = load_map()
    try:
        state = json.load(open(STATE))
    except Exception:
        state = {}
    today = datetime.date.today()
    if not since:
        since = max(FIRST, (today - datetime.timedelta(days=LOOKBACK)).isoformat()) if state else FIRST
    if test_items:
        items = [json.loads(urllib.request.urlopen(u, timeout=60).read()) for u in test_items]
    else:
        items = find_items(wgs84_bbox(blocks), since, today.isoformat())
    by_date = {}
    for it in items:
        by_date.setdefault(it["properties"]["datetime"][:10], []).append(it)
    log(f"{len(items)} pictures on {len(by_date)} dates since {since}")
    done = 0
    with rasterio.Env(**GDAL_ENV):
        for date in sorted(by_date):
            key = date + ":" + ",".join(sorted(i["id"] for i in by_date[date]))
            if state.get(date) == key and not test_items:
                continue                     # already looked at these exact pictures
            rec = do_date(date, by_date[date], blocks, fields, ramp)
            seen = len(rec["m"])
            if rec["blocks"] and seen:
                if outdir:
                    os.makedirs(outdir, exist_ok=True)
                    json.dump(rec, open(os.path.join(outdir, f"sat-d{date}.json"), "w"))
                else:
                    put_record("sat/d" + date, rec)
                done += 1
                log(f"{date}: {seen} fields clear, saved")
            else:
                log(f"{date}: cloud over the farm, nothing to save")
            state[date] = key
    if not outdir:
        json.dump(state, open(STATE, "w"))
    log(f"finished, {done} new date(s)")


if __name__ == "__main__":
    main()
