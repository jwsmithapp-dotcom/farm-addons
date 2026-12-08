"""Make background imagery for the field maps from free Copernicus data: a real-colour photo and a "styled" map
(flat modern colours for woodland, grass/crop, bare soil, buildings and water, with relief shading from the
Copernicus 30 m height model).

Usage: python3 imagery.py request.json OUTDIR
The request (a file in the app repo's requests/ folder) gives the map's grid origin (British National Grid),
pixel size and the area of each block in map units (metres from the origin). This finds the clearest recent
Sentinel-2 scene over the farm (Element 84 Earth Search, open data on AWS), cuts each block out on the map's own
grid, and writes OUTDIR/<block>.jpg plus OUTDIR/meta.json.  Contains modified Copernicus Sentinel data.
With "source": "esri" in the request, the sharp aerial photo comes from Esri World Imagery instead (imagery_esri.py).
"""
import json, sys, os, urllib.request
import numpy as np
import rasterio
from rasterio.vrt import WarpedVRT
from rasterio.enums import Resampling
from rasterio.transform import from_origin
from PIL import Image, ImageFilter

req = json.load(open(sys.argv[1])); out = sys.argv[2]; os.makedirs(out, exist_ok=True)
E0, N0 = req["origin"]
if req.get("source") == "esri":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import imagery_esri; imagery_esri.run(req, out); sys.exit(0)
if req.get("source") == "water":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import imagery_water; imagery_water.run(req, out); sys.exit(0)
if req.get("source") == "lidar":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import imagery_lidar; imagery_lidar.run(req, out); sys.exit(0)
STAC = "https://earth-search.aws.element84.com/v1/search"
body = {"collections": ["sentinel-2-l2a"], "bbox": req["bbox"], "datetime": req["datetime"],
        "query": {"eo:cloud_cover": {"lt": req.get("maxcloud", 5)}}, "limit": 60,
        "sortby": [{"field": "properties.eo:cloud_cover", "direction": "asc"}]}
r = urllib.request.Request(STAC, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
items = json.loads(urllib.request.urlopen(r, timeout=60).read())["features"]
print(f"[imagery] {len(items)} candidate scenes")

def grid(bounds, px):
    x0, y0, x1, y1 = bounds
    w, h = int(round((x1 - x0) / px)), int(round((y1 - y0) / px))
    return from_origin(E0 + x0, N0 + y1, px, px), w, h

def read(href, bounds, px, resampling, bands=None):
    tr, w, h = grid(bounds, px)
    with rasterio.open(href) as src:
        with WarpedVRT(src, crs="EPSG:27700", transform=tr, width=w, height=h, resampling=resampling, nodata=0) as v:
            return v.read(bands)

DEM = ["https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N51_00_W001_00_DEM/Copernicus_DSM_COG_10_N51_00_W001_00_DEM.tif",
       "https://copernicus-dem-30m.s3.amazonaws.com/Copernicus_DSM_COG_10_N51_00_E000_00_DEM/Copernicus_DSM_COG_10_N51_00_E000_00_DEM.tif"]
def height(bounds, px):
    tr, w, h = grid(bounds, px); z = np.full((h, w), np.nan, np.float32)
    for href in DEM:
        try:
            with rasterio.open(href) as src:
                with WarpedVRT(src, crs="EPSG:27700", transform=tr, width=w, height=h, resampling=Resampling.bilinear, nodata=-9999) as v:
                    d = v.read(1).astype(np.float32); m = d > -9000; z[m] = d[m]
        except Exception as e:
            print("[imagery] height data:", e)
    return np.nan_to_num(z, nan=float(np.nanmean(z)) if np.isfinite(z).any() else 0)
def hillshade(z, px, az=315, alt=40, exag=6):
    gy, gx = np.gradient(z * exag, px)
    slope = np.pi / 2 - np.arctan(np.hypot(gx, gy)); aspect = np.arctan2(-gx, gy)
    a, b = np.radians(az), np.radians(alt)
    return np.clip(np.sin(b) * np.sin(slope) + np.cos(b) * np.cos(slope) * np.cos(a - aspect), 0, 1)
# flat colours: (r,g,b) – soft, modern, sit well under the app's field colours
PAL = {"water": (110, 160, 196), "built": (200, 196, 190), "bare": (214, 196, 160), "sparse": (190, 198, 150),
       "green": (150, 184, 124), "lush": (112, 160, 104), "wood": (58, 104, 80)}
def styled(rgb, red, nir, z, px):
    ndvi = (nir - red) / np.maximum(nir + red, 1)
    bright = rgb.mean(0)
    cls = np.full(ndvi.shape, 3, np.uint8)                        # sparse
    cls[ndvi < 0.22] = 2                                           # bare soil
    cls[(ndvi < 0.18) & (bright > np.percentile(bright, 80))] = 1  # buildings, roads, yards
    cls[ndvi >= 0.45] = 4                                          # green crop / grass
    cls[ndvi >= 0.62] = 5                                          # lush
    cls[(ndvi >= 0.5) & (bright < np.percentile(bright, 18))] = 6  # woodland (dense and dark)
    cls[ndvi < 0.0] = 0                                            # water
    im = Image.fromarray(cls).filter(ImageFilter.ModeFilter(5)).filter(ImageFilter.ModeFilter(3))
    cls = np.array(im)
    cols = np.array([PAL[k] for k in ["water", "built", "bare", "sparse", "green", "lush", "wood"]], np.float32)
    out = cols[cls]
    edge = np.array(im.filter(ImageFilter.FIND_EDGES)) > 0
    out[edge] *= 0.84                                              # thin darker outline between areas
    hs = hillshade(z, px)
    out *= (0.72 + 0.4 * hs)[..., None]                            # relief shading
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))

areas = dict(req["blocks"])
if req.get("overview"): areas["_all"] = req["overview"]["bounds"]

env = dict(AWS_NO_SIGN_REQUEST="YES", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
           CPL_VSIL_CURL_ALLOWED_EXTENSIONS=".tif", GDAL_HTTP_MULTIRANGE="YES", GDAL_HTTP_MERGE_CONSECUTIVE_RANGES="YES")
chosen = None
with rasterio.Env(**env):
    for it in items:
        a = it["assets"]; scl = a.get("scl", {}).get("href"); vis = a.get("visual", {}).get("href")
        if not (scl and vis): continue
        ok = True
        for name, b in areas.items():
            s = read(scl, b, 20, Resampling.nearest, 1)
            bad = np.isin(s, [0, 1, 3, 8, 9, 10]).mean()   # no data, saturated, cloud shadow, cloud, cirrus
            if bad > 0.005: ok = False; break
        print(f"[imagery] {it['id']} {it['properties']['datetime'][:10]} cloud {it['properties'].get('eo:cloud_cover')}% -> {'clear' if ok else 'not clear over the farm'}")
        if ok: chosen = it; break
    if not chosen: sys.exit("[imagery] no clear scene found – try a wider date range")
    vis = chosen["assets"]["visual"]["href"]
    meta = {"scene": chosen["id"], "date": chosen["properties"]["datetime"][:10], "origin": [E0, N0],
            "attribution": f"Contains modified Copernicus Sentinel data {chosen['properties']['datetime'][:4]}; relief from Copernicus DEM GLO-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018, provided under COPERNICUS by the European Union and ESA", "images": {}}
    for name, b in areas.items():
        px = req["overview"]["px"] if name == "_all" else req["px"]
        rgb = read(vis, b, px, Resampling.cubic if name != "_all" else Resampling.average, [1, 2, 3]).astype(np.float32)
        # gentle levels: stretch 1st–99th percentile, slight gamma, so fields read clearly
        lo, hi = np.percentile(rgb[rgb > 0], [1, 99]) if (rgb > 0).any() else (0, 255)
        rgb = np.clip((rgb - lo) / max(1, hi - lo), 0, 1) ** 0.85 * 255
        img = Image.fromarray(np.moveaxis(rgb.astype(np.uint8), 0, -1))
        fn = f"{name}.jpg"; img.save(os.path.join(out, fn), quality=82, optimize=True, progressive=True)
        meta["images"][name] = {"file": fn, "bounds": b, "px": px, "size": img.size}
        # styled version
        red = read(chosen["assets"]["red"]["href"], b, px, Resampling.average, 1).astype(np.float32)
        nir = read(chosen["assets"]["nir"]["href"], b, px, Resampling.average, 1).astype(np.float32)
        st = styled(rgb, red, nir, height(b, px), px)
        sfn = f"{name}-styled.jpg"; st.save(os.path.join(out, sfn), quality=85, optimize=True, progressive=True)
        meta["images"][name]["styled"] = sfn
        print(f"[imagery] {name}: {img.size[0]}x{img.size[1]} px")
    json.dump(meta, open(os.path.join(out, "meta.json"), "w"), indent=1)
print("[imagery] done:", meta["scene"], meta["date"])
