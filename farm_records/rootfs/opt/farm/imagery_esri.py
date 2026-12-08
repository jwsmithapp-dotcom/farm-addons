"""Sharp aerial background for the field maps from Esri World Imagery (needs the add-on's "esri_api_key" – a free
ArcGIS Location Platform key with the Basemaps privilege). Called by imagery.py when the request has
"source": "esri".

For each block it fetches the photo tiles covering it, stitches them, re-projects onto the map's own grid
(British National Grid, metres from the request's origin) and writes OUTDIR/<block>.jpg, a "styled" version
OUTDIR/<block>-styled.jpg (flat modern colours worked out from the photo, with relief shading from the
Copernicus 30 m height model) and OUTDIR/meta.json with the attribution the app must show.
The key is never printed or saved with the pictures.
"""
import io, json, math, os, sys, time, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
import numpy as np
import rasterio
from rasterio.vrt import WarpedVRT
from rasterio.enums import Resampling
from rasterio.transform import from_origin, Affine
from rasterio.warp import reproject, transform_bounds
from PIL import Image, ImageFilter

R = 6378137.0
HALF = math.pi * R                       # 20037508.34 – half the Web Mercator world width in metres
# Esri's imagery basemap for API-key apps; the second is Esri's newer static-tiles service (512 px tiles)
TILE_URLS = [
    "https://ibasemaps-api.arcgis.com/arcgis/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    "https://static-map-tiles-api.arcgis.com/arcgis/rest/services/static-basemap-tiles-service/v1/arcgis/imagery/static/tile/{z}/{y}/{x}",
]
if os.environ.get("FARM_TILE_URL"): TILE_URLS = [os.environ["FARM_TILE_URL"]]     # for testing only
ATTRIB = "Imagery: Esri, Maxar, Earthstar Geographics, and the GIS User Community · Powered by Esri"

def key():
    k = os.environ.get("ESRI_KEY", "").strip()
    if not k:
        try: k = (json.load(open("/data/options.json")).get("esri_api_key") or "").strip()
        except Exception: pass
    if not k: sys.exit("[imagery] no Esri key – paste it into the add-on's settings (esri_api_key) and restart the add-on")
    return k

def get(url, k, tries=4):
    for t in range(tries):
        try:
            rq = urllib.request.Request(url + ("&" if "?" in url else "?") + "token=" + k,
                                        headers={"User-Agent": "FarmRecords/1.2 (J W Smith & Sons)", "Referer": "https://farmrecords.local/"})
            with urllib.request.urlopen(rq, timeout=40) as r:
                data = r.read(); ct = r.headers.get("Content-Type", "")
            if "json" in ct or data[:1] == b"{":          # Esri reports errors (bad key, no privilege) as JSON
                msg = json.loads(data).get("error", {}); raise RuntimeError(f"Esri said: {msg.get('code')} {msg.get('message')}")
            return data
        except RuntimeError: raise
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 498, 499): raise RuntimeError(f"Esri refused the key (HTTP {e.code}) – check it has Basemaps ticked and hasn't expired")
            if e.code == 404: return None              # no tile there
            err = e
        except Exception as e: err = e
        time.sleep(1.5 * (t + 1))
    raise RuntimeError(f"tile download kept failing: {type(err).__name__}")

def pick_source(k):
    """Find which tile service answers for this key, and its tile size."""
    errs = []
    for tpl in TILE_URLS:
        try:
            d = get(tpl.format(z=10, y=340, x=511), k)       # a tile over Hertfordshire
            if d: return tpl, Image.open(io.BytesIO(d)).size[0]
        except RuntimeError as e: errs.append(str(e))
    sys.exit("[imagery] couldn't get Esri imagery: " + "; ".join(errs))

def mosaic(bounds_bng, E0, N0, px, tpl, ts, k, pool):
    x0, y0, x1, y1 = bounds_bng
    pad = 60
    mx0, my0, mx1, my1 = transform_bounds("EPSG:27700", "EPSG:3857", E0 + x0 - pad, N0 + y0 - pad, E0 + x1 + pad, N0 + y1 + pad)
    lat = math.radians(51.9)                                 # the farm
    # zoom: tiles a bit sharper than the output pixel (ground metres per tile pixel = 2πR·cos(lat) / (ts·2^z))
    z = 0
    while 2 * HALF * math.cos(lat) / (ts * 2 ** z) > px * 0.8 and z < 19: z += 1
    tm = 2 * HALF / 2 ** z                                   # tile width in Mercator metres
    tx0, tx1 = int((mx0 + HALF) // tm), int((mx1 + HALF) // tm)
    ty0, ty1 = int((HALF - my1) // tm), int((HALF - my0) // tm)
    nx, ny = tx1 - tx0 + 1, ty1 - ty0 + 1
    print(f"[imagery]   zoom {z}: {nx * ny} tiles")
    canvas = np.zeros((ny * ts, nx * ts, 3), np.uint8)
    def fetch(ij):
        i, j = ij; d = get(tpl.format(z=z, y=ty0 + j, x=tx0 + i), k)
        if d:
            im = Image.open(io.BytesIO(d)).convert("RGB")
            if im.size != (ts, ts): im = im.resize((ts, ts))
            canvas[j * ts:(j + 1) * ts, i * ts:(i + 1) * ts] = np.asarray(im)
    list(pool.map(fetch, [(i, j) for j in range(ny) for i in range(nx)]))
    res = tm / ts
    src_tr = Affine(res, 0, tx0 * tm - HALF, 0, -res, HALF - ty0 * tm)
    w, h = int(round((x1 - x0) / px)), int(round((y1 - y0) / px))
    dst_tr = from_origin(E0 + x0, N0 + y1, px, px)
    dst = np.zeros((3, h, w), np.uint8)
    reproject(np.moveaxis(canvas, -1, 0), dst, src_transform=src_tr, src_crs="EPSG:3857",
              dst_transform=dst_tr, dst_crs="EPSG:27700", resampling=Resampling.lanczos if z > 14 else Resampling.average)
    return dst, nx * ny

DEM = ["https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N51_00_W001_00_DEM/Copernicus_DSM_COG_10_N51_00_W001_00_DEM.tif",
       "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N51_00_E000_00_DEM/Copernicus_DSM_COG_10_N51_00_E000_00_DEM.tif"]
def height(bounds, E0, N0, px):
    x0, y0, x1, y1 = bounds
    w, h = int(round((x1 - x0) / px)), int(round((y1 - y0) / px)); tr = from_origin(E0 + x0, N0 + y1, px, px)
    z = np.full((h, w), np.nan, np.float32)
    env = dict(AWS_NO_SIGN_REQUEST="YES", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif")
    with rasterio.Env(**env):
        for href in DEM:
            try:
                with rasterio.open(href) as src, WarpedVRT(src, crs="EPSG:27700", transform=tr, width=w, height=h,
                                                           resampling=Resampling.cubic, nodata=-9999) as v:
                    d = v.read(1).astype(np.float32); m = d > -9000; z[m] = d[m]
            except Exception as e:
                print("[imagery] height data:", type(e).__name__)
    return np.nan_to_num(z, nan=float(np.nanmean(z)) if np.isfinite(z).any() else 0)

def hillshade(z, px, az=315, alt=40, exag=6):
    gy, gx = np.gradient(z * exag, px)
    slope = np.pi / 2 - np.arctan(np.hypot(gx, gy)); aspect = np.arctan2(-gx, gy)
    a, b = np.radians(az), np.radians(alt)
    return np.clip(np.sin(b) * np.sin(slope) + np.cos(b) * np.cos(slope) * np.cos(a - aspect), 0, 1)

PAL = {"water": (110, 160, 196), "built": (200, 196, 190), "bare": (214, 196, 160), "sparse": (190, 198, 150),
       "green": (150, 184, 124), "lush": (112, 160, 104), "wood": (58, 104, 80)}
ORDER = ["water", "built", "bare", "sparse", "green", "lush", "wood"]

def styled(rgb8, z, px):
    """Flat colours from the photo alone: greenness (excess green) and brightness sort each spot into
    woodland / lush / green / sparse / bare / buildings & tracks / water, then areas are smoothed into clean
    shapes with a thin outline and the land's relief shaded in."""
    im = Image.fromarray(np.moveaxis(rgb8, 0, -1)).filter(ImageFilter.GaussianBlur(max(1.0, 2.5 / px)))
    a = np.asarray(im).astype(np.float32); r, g, b = a[..., 0], a[..., 1], a[..., 2]
    s = np.maximum(r + g + b, 1); exg = (2 * g - r - b) / s
    bright = s / 3; sat = a.max(-1) - a.min(-1)
    land = bright > 4
    bp = np.percentile(bright[land], [12, 85]) if land.any() else (40, 200)
    cls = np.full(r.shape, 2, np.uint8)                                   # bare soil
    cls[exg > 0.025] = 3                                                  # sparse / pale crop
    cls[exg > 0.06] = 4                                                   # green crop, grass
    cls[(exg > 0.10) & (bright > max(bp[0], 75))] = 5                              # lush
    cls[(exg > 0.03) & (bright < max(bp[0], 75))] = 6                              # woodland, hedges (dark green)
    cls[(sat < 22) & (bright > min(bp[1], 150))] = 1                                # buildings, roofs, concrete, tracks
    cls[(b > r + 6) & (b >= g) & (bright < 120)] = 0                      # water
    k = max(3, int(round(6 / px)) | 1)                                    # smooth to ~6 m shapes
    ci = Image.fromarray(cls).filter(ImageFilter.ModeFilter(min(k, 15))).filter(ImageFilter.ModeFilter(5))
    cls = np.array(ci)
    cols = np.array([PAL[c] for c in ORDER], np.float32)
    out = cols[cls]
    edge = np.array(ci.filter(ImageFilter.FIND_EDGES)) > 0
    out[edge] *= 0.84
    out *= (0.72 + 0.4 * hillshade(z, px))[..., None]
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))

def run(req, out):
    E0, N0 = req["origin"]; px = req.get("px", 1.25); k = key()
    tpl, ts = pick_source(k)
    print(f"[imagery] Esri imagery ({'static tiles' if 'static' in tpl else 'imagery tiles'}, {ts} px)")
    areas = dict(req["blocks"])
    if req.get("overview"): areas["_all"] = req["overview"]["bounds"]
    meta = {"source": "Esri World Imagery", "fetched": time.strftime("%Y-%m-%d"), "origin": [E0, N0],
            "attribution": ATTRIB, "relief": "Copernicus DEM GLO-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA",
            "images": {}}
    total = 0
    with ThreadPoolExecutor(6) as pool:
        for name, b in areas.items():
            p = req["overview"]["px"] if name == "_all" else px
            print(f"[imagery] {name}…")
            rgb, n = mosaic(b, E0, N0, p, tpl, ts, k, pool); total += n
            img = Image.fromarray(np.moveaxis(rgb, 0, -1))
            fn = f"{name}.jpg"; img.save(os.path.join(out, fn), quality=req.get("quality", 78), optimize=True, progressive=True)
            st = styled(rgb, height(b, E0, N0, p), p)
            sfn = f"{name}-styled.jpg"; st.save(os.path.join(out, sfn), quality=85, optimize=True, progressive=True)
            meta["images"][name] = {"file": fn, "styled": sfn, "bounds": b, "px": p, "size": img.size}
            print(f"[imagery] {name}: {img.size[0]}x{img.size[1]} px, {os.path.getsize(os.path.join(out, fn)) // 1024} KB")
    meta["tiles_used"] = total
    json.dump(meta, open(os.path.join(out, "meta.json"), "w"), indent=1)
    print(f"[imagery] done – {total} Esri tiles used (free allowance is 2 million a month)")
