# Farm Records

Runs the J W Smith & Sons field records app on this Home Assistant box, with its own secure Tailscale address.
Phones and tablets keep their own copy, so the app opens and works with no signal and syncs here when it can.

## Settings
- **admin_password** – optional. Leave it blank and the add-on makes up its own and keeps it.
- **users** – one entry per person: `name` (lower case, no spaces), `password`, `fullname`, `role`:
  `owner` (Michael), `editor` (can approve and change things), `worker` (Richard's job screen), `viewer` (look only).
- **tailscale_authkey** – a one-off key from the Tailscale admin page (Settings → Keys → Generate auth key).
  Only needed the first time.
- **public_link** – off: only devices signed in to your Tailscale can open the app. On: Tailscale Funnel puts the
  same https address on the open internet, so phones without Tailscale can use it – everyone still has to sign in
  with their app name and password, so make those passwords strong. Only the app, sign-in and the farm records are
  reachable; the database admin pages are shut off. Switch it off again and the app is private straight away.
  Needs Funnel allowed in the Tailscale admin page (if it isn't, the add-on log shows the link to allow it).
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
