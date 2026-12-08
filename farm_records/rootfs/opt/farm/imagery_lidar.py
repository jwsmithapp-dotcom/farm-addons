"""Ground height for the field maps from the Environment Agency's LIDAR Composite (1 m, 2022, Open Government
Licence). Called by imagery.py when the request has "source": "lidar".

For each block it fetches the bare-ground height (DTM) and, if available, the surface height with hedges, trees
and buildings (DSM) on the map's own grid (British National Grid, metres from the request's origin), and writes
16-bit PNGs: OUTDIR/<block>-dtm.png and <block>-dsm.png, where height = base + value/100 (centimetres above
"base", given per block in meta.json). Gaps in the survey are filled from the surrounding ground.
"""
import io, json, os, sys, time, urllib.request, urllib.parse, urllib.error
import rasterio.enums
import numpy as np
import rasterio
from PIL import Image

WCS = {"dtm": ("https://environment.data.gov.uk/spatialdata/lidar-composite-digital-terrain-model-dtm-1m/wcs",
                "13787b9a-26a4-4775-8523-806d13af58fc__Lidar_Composite_Elevation_DTM_1m"),
       "dsm": ("https://environment.data.gov.uk/spatialdata/lidar-composite-digital-surface-model-dsm-1m/wcs",
                "9ba4d5ac-d596-445a-9056-dae3ddec0178__Lidar_Composite_Elevation_DSM_1m")}
UA = {"User-Agent": "FarmRecords/1.3 (J W Smith & Sons field records)"}

def fetch(url, tries=4):
    err = None
    for t in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=180) as r: return r.read()
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace"); err = RuntimeError(f"HTTP {e.code} {body}")
            if e.code in (400, 404): break
        except Exception as e: err = e
        time.sleep(3 * (t + 1))
    raise RuntimeError(f"{type(err).__name__}: {err}")

def coverage(url, cid, bx, scale):
    q = [("service", "WCS"), ("version", "2.0.1"), ("request", "GetCoverage"), ("CoverageId", cid),
         ("format", "image/tiff"), ("subset", f"E({bx[0]:.1f},{bx[2]:.1f})"), ("subset", f"N({bx[1]:.1f},{bx[3]:.1f})")]
    if scale != 1: q.append(("SCALEFACTOR", f"{scale:g}"))
    data = fetch(url + "?" + urllib.parse.urlencode(q))
    if data[:5] in (b"<?xml", b"<ows:") or data[:1] == b"<": raise RuntimeError(data[:300].decode("utf-8", "replace"))
    return data

def grab(kind, E0, N0, b, px):
    url, cid = WCS[kind]
    x0, y0, x1, y1 = b
    W, H = int(round((x1 - x0) / px)), int(round((y1 - y0) / px))
    out = np.full((H, W), np.nan, np.float32)
    step = max(200, int(1500 // max(1, px)) * 1)            # ~1.5 km chunks at 1 m, bigger when coarser
    step = min(step, 1500)
    for r0 in range(0, H, step):
        for c0 in range(0, W, step):
            w, h = min(step, W - c0), min(step, H - r0)
            bx = (E0 + x0 + c0 * px, N0 + y1 - (r0 + h) * px, E0 + x0 + (c0 + w) * px, N0 + y1 - r0 * px)
            try: data = coverage(url, cid, bx, 1 / px)
            except RuntimeError:
                if px == 1 or px > 4: raise
                data = coverage(url, cid, bx, 1)               # server without scaling: take 1 m and shrink here
            with rasterio.MemoryFile(data) as mf, mf.open() as ds:
                a = ds.read(1, out_shape=(h, w), resampling=rasterio.enums.Resampling.average).astype(np.float32)
                if ds.nodata is not None: a[a == ds.nodata] = np.nan
            a[(a < -1000) | (a > 2000)] = np.nan
            out[r0:r0 + h, c0:c0 + w] = a
    return out

def fill(a):
    """Fill survey gaps by repeatedly averaging in from the edges."""
    m = np.isfinite(a)
    if m.all() or not m.any(): return np.nan_to_num(a, nan=0)
    a = a.copy(); a[~m] = np.nanmean(a)
    small = Image.fromarray(a).resize((max(1, a.shape[1] // 8), max(1, a.shape[0] // 8)), Image.BILINEAR)
    a[~m] = np.asarray(small.resize((a.shape[1], a.shape[0]), Image.BILINEAR))[~m]
    return a

def run(req, out):
    E0, N0 = req["origin"]; px = req.get("px", 2)
    areas = dict(req["blocks"])
    if req.get("overview"): areas["_all"] = req["overview"]["bounds"]
    svc = {}
    for kind in WCS:
        try:
            coverage(WCS[kind][0], WCS[kind][1], (E0 + 7000, N0 + 5000, E0 + 7050, N0 + 5050), 1); svc[kind] = 1
        except Exception as e: print(f"[imagery] LIDAR {kind} test: {str(e)[:200]}")
        print(f"[imagery] LIDAR {kind}: {'ok' if kind in svc else 'not available'}")
    if "dtm" not in svc: sys.exit("[imagery] couldn't reach the Environment Agency LIDAR service")
    meta = {"source": "Environment Agency LIDAR Composite 1m 2022", "fetched": time.strftime("%Y-%m-%d"), "origin": [E0, N0],
            "attribution": "Height data © Environment Agency copyright and/or database right 2022. All rights reserved. Open Government Licence.",
            "units": "height = base + value/100 metres", "images": {}}
    for name, b in areas.items():
        p = req["overview"]["px"] if name == "_all" else px
        ent = {"bounds": b, "px": p}
        for kind in svc:
            try:
                z = fill(grab(kind, E0, N0, b, p))
            except Exception as e:
                print(f"[imagery] {name} {kind}: {e}"); continue
            base = float(np.floor(z.min()))
            v = np.clip(np.round((z - base) * 100), 0, 65535).astype(np.uint16)
            fn = f"{name}-{kind}.png"; Image.fromarray(v).save(os.path.join(out, fn), optimize=True)
            ent[kind] = {"file": fn, "base": base, "min": round(float(z.min()), 2), "max": round(float(z.max()), 2)}
            ent["size"] = [v.shape[1], v.shape[0]]
            print(f"[imagery] {name} {kind}: {v.shape[1]}x{v.shape[0]}, {z.min():.1f}–{z.max():.1f} m")
        meta["images"][name] = ent
    json.dump(meta, open(os.path.join(out, "meta.json"), "w"), indent=1)
    print("[imagery] LIDAR done")
