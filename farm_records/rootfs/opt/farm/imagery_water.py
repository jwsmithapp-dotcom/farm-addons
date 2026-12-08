"""Official and mapped watercourses for the field maps. Called by imagery.py when the request has
"source": "water".

Collects, for the request's area:
  * Environment Agency datasets (Open Government Licence) through their OGC API – Features services: Statutory
    Main Rivers, plus any of the other river-network datasets listed in EA_SETS that answer;
  * OpenStreetMap (ODbL) through Overpass: rivers, streams, ditches, drains, canals, ponds and lakes,
    culverts, weirs and sluices.
Writes OUTDIR/water.json with every feature in the map's local metres (British National Grid minus origin):
  {"features":[{"s":source,"k":kind,"n":name,"t":"line"|"area"|"point","g":coords}], "sources":{...}}
"""
import json, os, sys, time, urllib.request, urllib.parse, urllib.error
from rasterio.warp import transform, transform_bounds

UA = {"User-Agent": "FarmRecords/1.4 (J W Smith & Sons field records)", "Accept": "application/json, application/geo+json"}
EA = "https://environment.data.gov.uk/spatialdata/{}/ogc/features/v1"
EA_SETS = {"statutory-main-river-map": "ea-main",
           "detailed-river-network": "ea-drn",
           "os-open-rivers": "os-rivers",
           "wfd-river-canal-and-surface-water-transfer-waterbodies-cycle-2": "ea-wfd"}
CRS = "http://www.opengis.net/def/crs/EPSG/0/27700"
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]

def get(url, data=None, tries=3, timeout=180):
    err = None
    for t in range(tries):
        try:
            rq = urllib.request.Request(url, data=data, headers=UA)
            with urllib.request.urlopen(rq, timeout=timeout) as r: return r.read()
        except urllib.error.HTTPError as e:
            err = RuntimeError(f"HTTP {e.code}")
            if e.code in (400, 404): break
        except Exception as e: err = e
        time.sleep(4 * (t + 1))
    raise RuntimeError(str(err))

def rnd(c): return [round(c[0], 1), round(c[1], 1)]

def ea(slug, src, box, E0, N0, out):
    base = EA.format(slug)
    cols = [c["id"] for c in json.loads(get(base + "/collections?f=json", tries=2)).get("collections", [])]
    n = 0
    for cid in cols:
        url = base + f"/collections/{urllib.parse.quote(cid)}/items?" + urllib.parse.urlencode(
            {"bbox": ",".join(f"{v:.0f}" for v in box), "bbox-crs": CRS, "crs": CRS, "limit": 1000, "f": "json"})
        pages = 0
        while url and pages < 50:
            j = json.loads(get(url)); pages += 1
            for f in j.get("features", []):
                g, p = f.get("geometry") or {}, f.get("properties") or {}
                name = next((str(p[k]) for k in p if k.lower() in ("name", "river_name", "watercourse_name", "wb_name", "name1") and p[k]), "")
                kind = "main river" if src == "ea-main" else str(next((p[k] for k in p if k.lower() in ("form", "type", "watercourse_type", "feature_type") and p[k]), "watercourse")).lower()
                lines = g.get("coordinates", [])
                if g.get("type") == "LineString": lines = [lines]
                elif g.get("type") != "MultiLineString": continue
                for ln in lines:
                    out.append({"s": src, "k": kind, "n": name, "t": "line", "g": [rnd([c[0] - E0, c[1] - N0]) for c in ln]}); n += 1
            url = next((l["href"] for l in j.get("links", []) if l.get("rel") == "next"), None)
    return n

def osm(box, E0, N0, out):
    w, s, e, n = transform_bounds("EPSG:27700", "EPSG:4326", *box)
    bb = f"{s:.5f},{w:.5f},{n:.5f},{e:.5f}"
    q = f"""[out:json][timeout:150];
(way["waterway"]({bb});way["natural"="water"]({bb});relation["natural"="water"]({bb});
 way["landuse"="reservoir"]({bb});way["landuse"="basin"]({bb});way["tunnel"="culvert"]({bb});
 node["waterway"~"weir|sluice_gate|dam|lock_gate|waterfall"]({bb});node["man_made"="outfall"]({bb}););out geom;"""
    j = None
    for u in OVERPASS:
        try: j = json.loads(get(u, data=urllib.parse.urlencode({"data": q}).encode(), timeout=200)); break
        except Exception as ex: print("[imagery] OpenStreetMap:", u.split("/")[2], ex)
    if j is None: return 0
    cnt = 0
    def proj(pts):
        xs, ys = transform("EPSG:4326", "EPSG:27700", [p["lon"] for p in pts], [p["lat"] for p in pts])
        return [rnd([x - E0, y - N0]) for x, y in zip(xs, ys)]
    for el in j.get("elements", []):
        tg = el.get("tags", {}); name = tg.get("name", "")
        if el["type"] == "node":
            kind = tg.get("waterway") or tg.get("man_made") or "structure"
            out.append({"s": "osm", "k": kind, "n": name, "t": "point", "g": proj([el])[0]}); cnt += 1; continue
        if tg.get("tunnel") == "culvert": kind = "culvert"
        elif tg.get("waterway"): kind = tg["waterway"]
        else: kind = tg.get("water") or tg.get("landuse") or "water"
        if el["type"] == "way" and el.get("geometry"):
            area = el["geometry"][0] == el["geometry"][-1] and not tg.get("waterway") or tg.get("waterway") == "riverbank"
            out.append({"s": "osm", "k": kind, "n": name, "t": "area" if area else "line", "g": proj(el["geometry"])}); cnt += 1
        elif el["type"] == "relation":
            for m in el.get("members", []):
                if m.get("geometry") and m.get("role") == "outer":
                    out.append({"s": "osm", "k": kind, "n": name, "t": "area", "g": proj(m["geometry"])}); cnt += 1
    return cnt

def run(req, out):
    E0, N0 = req["origin"]
    x0, y0, x1, y1 = req.get("bounds") or req["overview"]["bounds"]; pad = req.get("pad", 500)
    box = (E0 + x0 - pad, N0 + y0 - pad, E0 + x1 + pad, N0 + y1 + pad)
    feats, sources = [], {}
    for slug, src in EA_SETS.items():
        try:
            n = ea(slug, src, box, E0, N0, feats); print(f"[imagery] {slug}: {n} lines"); sources[src] = slug
        except Exception as ex: print(f"[imagery] {slug}: not available ({str(ex)[:120]})")
    n = osm(box, E0, N0, feats); print(f"[imagery] OpenStreetMap: {n} water features")
    if n: sources["osm"] = "OpenStreetMap"
    if not feats: sys.exit("[imagery] no water data could be fetched")
    json.dump({"origin": [E0, N0], "fetched": time.strftime("%Y-%m-%d"), "sources": sources,
               "attribution": "Rivers: © Environment Agency copyright and/or database right, Open Government Licence; © OpenStreetMap contributors (ODbL)",
               "features": feats}, open(os.path.join(out, "water.json"), "w"), separators=(",", ":"))
    print(f"[imagery] water done – {len(feats)} features")
