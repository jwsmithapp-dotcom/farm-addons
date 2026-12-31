# Farm Records

Runs the J W Smith & Sons field records app on this Home Assistant box, with its own secure Tailscale address.
Phones and tablets keep their own copy, so the app opens and works with no signal and syncs here when it can.

## Settings
- **admin_password** – optional. Leave it blank and the add-on makes up its own and keeps it.
- **users** – one entry per person: `name` (lower case, no spaces), `password`, `fullname`, `role`:
  `owner` (Michael), `editor` (can approve and change things), `worker` (Richard's job screen), `viewer` (look only).
  Changing someone's password signs them out on every device; restarting or updating the add-on doesn't.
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
- **Forecast** – nothing to set up in the add-on: every 30 minutes it copies the forecast that Home Assistant already has
  (hourly for about 3 days, daily for 7) into `weather/forecast`, and the app shows it on the Weather tab. It uses the
  **Met Office** integration if Home Assistant has it (Settings › Devices & services › Met Office, with a Weather DataHub
  "Site Specific Global Spot" key – the free plan is plenty), otherwise Met.no. The add-on only asks Home Assistant,
  never the Met Office itself, so it adds nothing to the key's daily allowance.
- **weather_forecast** – optional: the Home Assistant weather entity to use (e.g. `weather.met_office_home`) if it
  picks the wrong one. Leave blank to choose automatically (Met Office first).
- Readings are kept as `weather/live` and one record per day (`weather/dYYYY-MM-DD`, a row every 5 minutes, times in UTC).
  The nightly copy adds `exports/weather.csv` and `exports/rain-daily.csv`. Every hour the add-on also sends
  `exports/weather-latest.json` (the latest reading and the last 3 days) to the same branch.

## Satellite crop cover (NDVI)
Every night, just before the nightly copy, the server looks for new Sentinel-2 pictures of the farm (free
Copernicus data from Element 84 Earth Search on AWS – no account or key needed), leaves out cloud and cloud shadow,
and saves one record per picture date: `sat/dYYYY-MM-DD` (each block's NDVI picture in the app's colours, and each
field's average where at least 80% of the field was clear). The Map tab's Satellite view shows them after the
one-off MySOYL copy that ends on 13 Nov 2026. Dates that were all cloud are remembered in `/data/ndvi_state.json`
and not fetched again. The nightly copy adds `exports/ndvi.csv` (date, field, NDVI, source).
Pixels the satellite data calls "unclassified" count as cloud, because they are mostly thin cloud. When two satellites
pass on the same day, the second fills the first one's gaps. If the rules change, every date since 14 Nov 2026 is
looked at again, and a picture that no longer passes is taken away.
Landsat 8 and 9 pictures (free, Microsoft Planetary Computer, no account) are kept apart as `landsat/dYYYY-MM-DD`. Their
squares are 30 m: use them for field averages only, never for variable rate maps.
Field outlines come from the app, including any redrawn in Settings › Fields. Contains modified Copernicus Sentinel data.

## Rec mailbox
Gatekeeper rec files that arrive by email go into the app by themselves: `recmail.py` looks in one mailbox every 5
minutes and saves each new .xml in the records as `recin/<id>`. The app's Jobs page shows it, checks it, and waits for
someone to send the job out. Leave **rec_mailbox** blank to switch this off.

- Use a mailbox kept only for recs, never your own. The add-on opens it read-only and sends nothing.
- **rec_mailbox** – its address. **rec_mailbox_password** – for Gmail, an *app password* (needs 2-Step Verification;
  Google Account › Security › App passwords), not the normal one.
- **rec_mailbox_server** – `imap.gmail.com` unless it's another provider. Outlook.com and Hotmail need a kind of sign-in
  this doesn't do.
- **rec_senders** – optional. Only emails from these addresses are read. A forwarded email comes from whoever forwarded it.
- An email with a PDF but no .xml is shown in the app as "came without its file".

## Pesticides register
When a rec file is loaded in the app, or a job from one is waiting for approval, `register.py` looks each product up by
MAPP number on the HSE Pesticides Register (secure.pesticides.gov.uk/pestreg) and keeps the answer in the records as
`pestreg/<MAPP>`: actives and strength, crops, LERAP, approval end date. Read again weekly, one product every 2 seconds.
`pestreg/status` shows whether the register can be reached; until it has been, the app shows no register checks.
To try it by hand: `python3 /opt/farm/register.py --lookup 18298`.

## Doors, fans and cameras (the app's Live tab)
The app never talks to Home Assistant itself. A small helper in the add-on (`live.py`, behind `/live/` on the app's
address) does it for the app, using the add-on's own Home Assistant access. So people only need the app's machine
shared in Tailscale and an app sign-in, not a Home Assistant login, and they see only what the owner allows.

- **What's linked and who may do what** is set by the owner in the app: Settings › Live (record `settings/live`,
  which only an owner can change). Each door, fan and camera is picked from Home Assistant's own list. For each person
  and device: None, See or Use. The owner can do everything. Anyone who may work a door can also see that door's camera.
- **Doors**: Open / Close (and Stop if set) press the relay set for it. The app only turns the relay on; the relay's
  own auto-off setting (on the Shelly) turns it off again, so set that there. A `cover.` entity works too. An
  open/closed sensor (`binary_sensor`, on = open, or a cover) is optional; without one the app shows the last press.
- **Cameras**: the app asks for a fresh picture every couple of seconds while the tab is open; pictures are not kept.
- **Grain fans**: Auto / On / Off. On and Off are one-off presses and leave Auto. On Auto the helper checks once a
  minute: the weather station's latest reading (`weather/live`, under 15 minutes old) against the grain temperature
  (a Home Assistant sensor, or a figure typed in Settings › Live), the air humidity and temperature limits, and the
  shortest time between switches. Missing readings mean off. A fan that isn't on Auto is never switched by the helper,
  so switching it from Home Assistant works as before; such changes are still logged.
- **Log**: every press, every automatic switch and every change made outside the app is kept as `devlog/<time>-<device>`
  (who, what, when, whether it worked). Only the farm server can write these.
- Nothing is ever queued: with no signal the app can't press anything.
