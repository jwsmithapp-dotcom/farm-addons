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
The add-on takes the station's readings straight off the farm Wi-Fi, keeps them in the records and the app shows them
(Weather tab, and the weather stamp on Richard's spray jobs). Nothing goes through the internet for this.

Set the gateway up once, in the **Ecowitt app** on your phone (same Wi-Fi as the gateway):
1. Add the GW1200 gateway in the app and connect it to the farm Wi-Fi, as Ecowitt's instructions say.
2. Open the gateway → **Others** (or **More**) → **DIY Upload Servers** → **Customized** and fill in:
   - **Customized:** Enable · **Protocol:** Ecowitt
   - **Server IP / Hostname:** the Home Assistant box's address on the farm network (Settings → System → Network in Home Assistant, e.g. `192.168.1.50`)
   - **Path:** `/data/report/` · **Port:** `8098` · **Upload interval:** `60` seconds
3. Save. Within a minute the app's **Weather** tab shows "Live".

- **weather_passkey** – optional. Leave it blank. If it's filled in, only a gateway sending that PASSKEY is accepted.
- The add-on listens on port 8098 (shown under the add-on's *Network* settings). Don't change it unless the gateway is changed to match.
- Readings are kept as `weather/live` and one record per day (`weather/dYYYY-MM-DD`, a row every 5 minutes, times in UTC).
  The nightly copy adds `exports/weather.csv` and `exports/rain-daily.csv`.
