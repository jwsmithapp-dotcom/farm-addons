#!/bin/bash
# Farm Records add-on: CouchDB (the shared records) + nginx (the app) + Tailscale (its own secure address)
# + a helper that picks up approved changes from GitHub and sends a nightly copy of the records back.
set -u
OPT=/data/options.json
opt() { jq -r "$1 // empty" "$OPT"; }
log() { echo "[farm] $(date '+%Y-%m-%d %H:%M:%S') $*"; }

# database admin password: the one in the settings if given, otherwise one made up and kept in /data
ADMIN_PW="$(opt .admin_password)"
if [ -z "$ADMIN_PW" ]; then
  [ -s /data/admin_password ] || head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' > /data/admin_password
  ADMIN_PW="$(cat /data/admin_password)"
fi
printf '%s' "$ADMIN_PW" > /data/admin_password; chmod 600 /data/admin_password

# sign-in secret and server id kept in /data, so phones stay signed in after an update or restart
[ -s /data/couch_secret ] || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > /data/couch_secret
[ -s /data/couch_uuid ] || head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n' > /data/couch_uuid
chmod 600 /data/couch_secret
mkdir -p /data/couchdb /data/www /data/tailscale /data/repo /var/log/nginx /var/run/tailscale
chown -R couchdb:couchdb /data/couchdb

# ---- CouchDB ----
cat > /opt/couchdb/etc/local.d/farm.ini <<INI
[couchdb]
database_dir = /data/couchdb
view_index_dir = /data/couchdb
single_node = true
uuid = $(cat /data/couch_uuid)
max_document_size = 8000000
[chttpd]
bind_address = 127.0.0.1
port = 5984
[chttpd_auth]
secret = $(cat /data/couch_secret)
; stay signed in on a device for 400 days, and keep the sign-in fresh while it's used
timeout = 34560000
allow_persistent_cookies = true
same_site = strict
[admins]
admin = ${ADMIN_PW}
INI
chown couchdb:couchdb /opt/couchdb/etc/local.d/farm.ini
log "starting the database"
if command -v gosu >/dev/null; then gosu couchdb /opt/couchdb/bin/couchdb & else su -s /bin/sh couchdb -c /opt/couchdb/bin/couchdb & fi
COUCH_PID=$!
for i in $(seq 1 60); do curl -fs http://127.0.0.1:5984/_up >/dev/null && break; sleep 2; done
python3 /opt/farm/setup.py || log "WARNING: database setup reported a problem (see above)"

# ---- the app ----
log "starting the web server"
nginx -c /opt/farm/nginx.conf &
NGINX_PID=$!

# ---- weather station: read the Ecowitt sensors from Home Assistant once a minute ----
log "starting the weather station reader"
python3 /opt/farm/weather.py &
WX_PID=$!

# ---- doors, fans and cameras for the app's Live tab ----
log "starting the doors, fans and cameras helper"
python3 /opt/farm/live.py &
LIVE_PID=$!

# ---- pesticides register: actives and approval dates for the products on a rec ----
log "starting the pesticides register look-up"
python3 /opt/farm/register.py &
REG_PID=$!

# ---- rec mailbox: rec files that arrive by email ----
log "starting the rec mailbox reader"
python3 /opt/farm/recmail.py &
MAIL_PID=$!

# ---- Tailscale: its own address, e.g. https://farmrecords.<your-tailnet>.ts.net ----
log "starting Tailscale"
tailscaled --state=/data/tailscale/tailscaled.state --socket=/var/run/tailscale/tailscaled.sock --tun=userspace-networking >/var/log/tailscaled.log 2>&1 &
TS_PID=$!
sleep 3
HOST="$(opt .tailscale_hostname)"; KEY="$(opt .tailscale_authkey)"
ts_up() {
  if tailscale status >/dev/null 2>&1; then return 0; fi
  if [ -n "$KEY" ]; then
    tailscale up --authkey="$KEY" --hostname="$HOST" >/tmp/tsup.log 2>&1 && return 0
  else
    # ask for a sign-in link and show it in the log
    pgrep -f "tailscale up" >/dev/null || (tailscale up --hostname="$HOST" >/tmp/tsup.log 2>&1 &)
    sleep 5
  fi
  URL="$(grep -o 'https://login.tailscale.com[^ ]*' /tmp/tsup.log 2>/dev/null | tail -1)"
  [ -n "$URL" ] && log "Tailscale isn't signed in yet – open this link to approve it: $URL"
  return 1
}
ts_serve() { tailscale serve --bg --https=443 http://127.0.0.1:8099 >/dev/null 2>&1; }
ts_up && ts_serve && SERVING=1
# ---- keep things up to date ----
/opt/farm/update.sh || true
EXPORT_AT="$(opt .export_time)"; LAST_EXPORT=""; LAST_WX=""; LAST_SAT=""
tailscale status >/dev/null 2>&1 && log "running – the app is at https://${HOST}.$(tailscale status --json | jq -r .MagicDNSSuffix)"
while true; do
  if ! kill -0 "$WX_PID" 2>/dev/null; then log "weather reader stopped – starting it again"; python3 /opt/farm/weather.py & WX_PID=$!; fi
  if ! kill -0 "$LIVE_PID" 2>/dev/null; then log "doors, fans and cameras helper stopped – starting it again"; python3 /opt/farm/live.py & LIVE_PID=$!; fi
  if ! kill -0 "$REG_PID" 2>/dev/null; then log "pesticides register look-up stopped – starting it again"; python3 /opt/farm/register.py & REG_PID=$!; fi
  if ! kill -0 "$MAIL_PID" 2>/dev/null; then log "rec mailbox reader stopped – starting it again"; python3 /opt/farm/recmail.py & MAIL_PID=$!; fi
  for p in $COUCH_PID $NGINX_PID $TS_PID; do
    if ! kill -0 "$p" 2>/dev/null; then log "a service stopped – restarting the add-on"; exit 1; fi
  done
  # until Tailscale is signed in, check every 30 seconds (showing the sign-in link);
  # as soon as it is, switch on the https address; after that check for updates every 5 minutes
  if ! tailscale status >/dev/null 2>&1; then ts_up || { sleep 30; continue; }; fi
  if [ -z "${SERVING:-}" ]; then ts_serve && { SERVING=1; log "Tailscale signed in – the app is at https://${HOST}.$(tailscale status --json | jq -r .MagicDNSSuffix)"; }; fi
  sleep 300
  /opt/farm/update.sh || true
  ts_serve || true
  NOW="$(date +%H:%M)"; TODAY="$(date +%F)"
  if [[ "$NOW" > "$EXPORT_AT" || "$NOW" == "$EXPORT_AT" ]] && [ "$LAST_EXPORT" != "$TODAY" ]; then
    # new satellite pictures first (crop cover, NDVI), so tonight's copy has them
    if [ "$LAST_SAT" != "$TODAY" ]; then timeout 1800 python3 /opt/farm/ndvi.py || log "satellite pictures: problem (see above), will try again tomorrow"; LAST_SAT="$TODAY"; fi
    /opt/farm/export.sh && LAST_EXPORT="$TODAY"
  fi
  # the latest weather goes up every hour (so the Claude version can copy it in)
  HOUR="$(date +%F-%H)"
  if [ "$LAST_WX" != "$HOUR" ]; then
    WXOUT="$(/opt/farm/export.sh weather)" || echo "$WXOUT"; LAST_WX="$HOUR"
  fi
done
