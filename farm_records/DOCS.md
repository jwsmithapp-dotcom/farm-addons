# Farm Records

Runs the J W Smith & Sons field records app on this Home Assistant box, with its own secure Tailscale address.
Phones and tablets keep their own copy, so the app opens and works with no signal and syncs here when it can.

## Settings
- **admin_password** – optional. Leave it blank and the add-on makes up its own and keeps it.
- **users** – one entry per person: `name` (lower case, no spaces), `password`, `fullname`, `role`:
  `owner` (Michael), `editor` (can approve and change things), `worker` (Richard's job screen), `viewer` (look only).
- **tailscale_authkey** – a one-off key from the Tailscale admin page (Settings → Keys → Generate auth key).
  Only needed the first time.
- **github_repo / github_token** – where approved changes come from and the nightly copy goes.
  The token is a fine-grained GitHub token with read and write access to the contents of that one repository.
- **export_time** – when the nightly copy is sent (default 02:00).
- **esri_api_key** – optional. A free ArcGIS Location Platform key with only *Basemaps* ticked, used to fetch the
  sharp aerial photo behind the field maps. Keys last up to a year, so make a new one each December.

Everything the add-on keeps is in Home Assistant's backups.

## One-off jobs (for Claude)
A job the server should run once (map imagery, height data, water data…) can ship inside the add-on as
`rootfs/opt/farm/jobs/<date>-imagery-<what>.json`, so a new ability and its first run arrive in a single update –
no separate request in the Farm-records repo. Each job file runs once (tracked in /data/requests-done) and its
results go to the `imagery` branch of Farm-records. Files in Farm-records `requests/` still work too.

## Weather station (Ecowitt GW1202)
The weather station's gateway already sends its readings to Home Assistant's own **Ecowitt** integration, and it has
only one custom upload slot, so leave its upload settings as they are. The add-on reads those sensors from Home
Assistant once a minute, keeps them in the records, and the app shows them (Weather tab, and the weather stamp on
Richard's spray jobs). Wind is saved in mph whatever units Home Assistant shows; temperatures in °C, rain in mm.

- Nothing to set up: the add-on finds the Ecowitt sensors itself (wind speed, gust, direction, outdoor temperature and
  humidity, rain rate, daily/yearly/total rain, pressure, solar radiation, UV, batteries). The add-on log lists which
  sensor it used for each reading when it starts.
- **weather_sensors** – optional, only if it picks the wrong sensor. One line per reading, `key=sensor.entity_id`, e.g.
  `ws=sensor.gw1200a_wind_speed`. Keys: `ws` wind, `wg` gust, `wd` direction, `t` temperature, `rh` humidity,
  `rr` rain rate, `rd` daily rain, `total` total rain, `yearly` yearly rain, `p` pressure, `sr` solar radiation, `uv` UV.
- Readings are kept as `weather/live` and one record per day (`weather/dYYYY-MM-DD`, a row every 5 minutes, times in UTC).
  The nightly copy adds `exports/weather.csv` and `exports/rain-daily.csv`. Every hour the add-on also sends
  `exports/weather-latest.json` (the latest reading and the last 3 days) to the same branch.

## Satellite crop cover (NDVI)
Every night, just before the nightly copy, the server looks for new Sentinel-2 pictures of the farm (free
Copernicus data from Element 84 Earth Search on AWS – no account or key needed), leaves out cloud and cloud shadow,
and saves one record per picture date: `sat/dYYYY-MM-DD` (each block's NDVI picture in the app's colours, and each
field's average where at least 80% of the field was clear). The Map tab's Satellite view shows them after the
one-off MySOYL copy that ends on 13 Nov 2026. Dates that were all cloud are remembered in `/data/ndvi_state.json`
and not fetched again. The nightly copy adds `exports/ndvi.csv` (date, field, NDVI).
Field outlines come from the app, including any redrawn in Settings › Fields. Contains modified Copernicus Sentinel data.
