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
