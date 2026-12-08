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

mkdir -p /data/couchdb /data/www /data/tailscale /data/repo /var/log/nginx /var/run/tailscale
chown -R couchdb:couchdb /data/couchdb

# ---- CouchDB ----
cat > /opt/couchdb/etc/local.d/farm.ini <<INI
[couchdb]
database_dir = /data/couchdb
view_index_dir = /data/couchdb
single_node = true
max_document_size = 8000000
[chttpd]
bind_address = 127.0.0.1
port = 5984
[chttpd_auth]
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

# ---- Tailscale: its own address, e.g. https://farmrecords.<your-tailnet>.ts.net ----
log "starting Tailscale"
tailscaled --state=/data/tailscale/tailscaled.state --socket=/var/run/tailscale/tailscaled.sock --tun=userspace-networking >/var/log/tailscaled.log 2>&1 &
TS_PID=$!
sleep 3
HOST="$(opt .tailscale_hostname)"; KEY="$(opt .tailscale_authkey)"
if tailscale status >/dev/null 2>&1; then
  tailscale up --hostname="$HOST" >/dev/null 2>&1 || true
elif [ -n "$KEY" ]; then
  tailscale up --authkey="$KEY" --hostname="$HOST" || log "WARNING: Tailscale sign-in failed – check the auth key"
else
  log "Tailscale isn't signed in yet. Open this link to add it to your tailnet:"
  tailscale up --hostname="$HOST" --qr=false 2>&1 | grep -o 'https://login.tailscale.com[^ ]*' | head -1 &
fi
tailscale serve --bg --https=443 http://127.0.0.1:8099 >/dev/null 2>&1 || log "WARNING: couldn't turn on the https address yet (it will retry)"

# ---- keep things up to date ----
/opt/farm/update.sh || true
EXPORT_AT="$(opt .export_time)"; LAST_EXPORT=""
log "running – the app is at https://${HOST}.$(tailscale status --json 2>/dev/null | jq -r '.MagicDNSSuffix // "your-tailnet.ts.net"')"
while true; do
  for p in $COUCH_PID $NGINX_PID $TS_PID; do
    if ! kill -0 "$p" 2>/dev/null; then log "a service stopped – restarting the add-on"; exit 1; fi
  done
  sleep 300
  /opt/farm/update.sh || true
  tailscale serve --bg --https=443 http://127.0.0.1:8099 >/dev/null 2>&1 || true
  NOW="$(date +%H:%M)"; TODAY="$(date +%F)"
  if [[ "$NOW" > "$EXPORT_AT" || "$NOW" == "$EXPORT_AT" ]] && [ "$LAST_EXPORT" != "$TODAY" ]; then
    /opt/farm/export.sh && LAST_EXPORT="$TODAY"
  fi
done
