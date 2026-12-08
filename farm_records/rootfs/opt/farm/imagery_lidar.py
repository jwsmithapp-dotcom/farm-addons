"""Ground height for the field maps from the Environment Agency's LIDAR Composite (1 m, 2022, Open Government
Licence). Called by imagery.py when the request has "source": "lidar".

For each block it fetches the bare-ground height (DTM) and, if available, the surface height with hedges, trees
and buildings (DSM) on the map's own grid (British National Grid, metres from the request's origin), and writes
16-bit PNGs: OUTDIR/<block>-dtm.png and <block>-dsm.png, where height = base + value/100 (centimetres above
"base", given per block in meta.json). Gaps in the survey are filled from the surrounding ground.
"""
import io, json, os, sys, time, urllib.request, urllib.parse
import numpy as np
import rasterio
from PIL import Image

SVC = "https://environment.data.gov.uk/image/rest/services/SURVEY/{}/ImageServer"
LAYERS = {"dtm": ["LIDAR_Composite_1m_DTM_2022_Elevation"],
          "dsm": ["LIDAR_Composite_1m_DSM_2022_Elevation", "LIDAR_Composite_1m_FZ_DSM_2022_Elevation"]}
UA = {"User-Agent": "FarmRecords/1.3 (J W Smith & Sons field records)"}

def fetch(url, tries=4):
    err = None
    for t in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=120) as r: return r.read()
        except Exception as e: err = e; time.sleep(3 * (t + 1))
    raise RuntimeError(f"{type(err).__name__}: {err}")

def info(name):
    try:
        j = json.loads(fetch(SVC.format(name) + "?f=json", 2))
        if "error" in j: return None
        return j
    except Exception: return None

def grab(name, E0, N0, b, px, maxw):
    x0, y0, x1, y1 = b
    W, H = int(round((x1 - x0) / px)), int(round((y1 - y0) / px))
    out = np.full((H, W), np.nan, np.float32)
    step = max(256, min(maxw, 2000))
    for r0 in range(0, H, step):
        for c0 in range(0, W, step):
            w, h = min(step, W - c0), min(step, H - r0)
            bx = (E0 + x0 + c0 * px, N0 + y1 - (r0 + h) * px, E0 + x0 + (c0 + w) * px, N0 + y1 - r0 * px)
            q = urllib.parse.urlencode({"bbox": ",".join(f"{v:.2f}" for v in bx), "bboxSR": 27700, "imageSR": 27700,
                                        "size": f"{w},{h}", "format": "tiff", "pixelType": "F32", "noData": -9999,
                                        "interpolation": "RSP_BilinearInterpolation", "f": "image"})
            data = fetch(SVC.format(name) + "/exportImage?" + q)
            if data[:1] == b"{": raise RuntimeError(json.loads(data).get("error", {}).get("message", "error"))
            with rasterio.MemoryFile(data) as mf, mf.open() as ds:
                a = ds.read(1, out_shape=(h, w)).astype(np.float32)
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
    for kind, names in LAYERS.items():
        for n in names:
            j = info(n)
            if j: svc[kind] = (n, int(j.get("maxImageWidth", 4000))); break
        print(f"[imagery] LIDAR {kind}: {svc[kind][0] if kind in svc else 'not available'}")
    if "dtm" not in svc: sys.exit("[imagery] couldn't reach the Environment Agency LIDAR service")
    meta = {"source": "Environment Agency LIDAR Composite 1m 2022", "fetched": time.strftime("%Y-%m-%d"), "origin": [E0, N0],
            "attribution": "Height data © Environment Agency copyright and/or database right 2022. All rights reserved. Open Government Licence.",
            "units": "height = base + value/100 metres", "images": {}}
    for name, b in areas.items():
        p = req["overview"]["px"] if name == "_all" else px
        ent = {"bounds": b, "px": p}
        for kind, (svcname, maxw) in svc.items():
            try:
                z = fill(grab(svcname, E0, N0, b, p, maxw))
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
