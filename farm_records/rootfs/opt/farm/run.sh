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
PUBLIC="$(opt .public_link)"
# private (Tailscale devices only) unless public_link is switched on, then Tailscale Funnel puts the same address
# on the open internet so phones without Tailscale can use it (still needs an app sign-in)
ts_serve() {
  if [ "$PUBLIC" = "true" ]; then
    if timeout 30 tailscale funnel --bg --https=443 http://127.0.0.1:8099 >/tmp/tsfunnel.log 2>&1; then return 0; fi
    log "couldn't switch on the public link – still private for now. Tailscale said: $(tr '\n' ' ' </tmp/tsfunnel.log | tail -c 400)"
  fi
  tailscale serve --bg --https=443 http://127.0.0.1:8099 >/dev/null 2>&1
}
# first time after a start: clear any old setting (so switching public_link off really takes it off the internet)
ts_first() {
  tailscale serve reset >/dev/null 2>&1
  ts_serve || return 1
  if [ "$PUBLIC" = "true" ] && tailscale funnel status 2>/dev/null | grep -qi funnel; then
    log "public link ON – anyone can reach the sign-in page at https://${HOST}.$(tailscale status --json | jq -r .MagicDNSSuffix) (give it up to 10 minutes the first time)"
  else
    log "public link off – only devices on your Tailscale can reach the app"
  fi
}
ts_up && ts_first && SERVING=1
# ---- keep things up to date ----
/opt/farm/update.sh || true
EXPORT_AT="$(opt .export_time)"; LAST_EXPORT=""
tailscale status >/dev/null 2>&1 && log "running – the app is at https://${HOST}.$(tailscale status --json | jq -r .MagicDNSSuffix)"
while true; do
  for p in $COUCH_PID $NGINX_PID $TS_PID; do
    if ! kill -0 "$p" 2>/dev/null; then log "a service stopped – restarting the add-on"; exit 1; fi
  done
  # until Tailscale is signed in, check every 30 seconds (showing the sign-in link);
  # as soon as it is, switch on the https address; after that check for updates every 5 minutes
  if ! tailscale status >/dev/null 2>&1; then ts_up || { sleep 30; continue; }; fi
  if [ -z "${SERVING:-}" ]; then ts_first && { SERVING=1; log "Tailscale signed in – the app is at https://${HOST}.$(tailscale status --json | jq -r .MagicDNSSuffix)"; }; fi
  sleep 300
  /opt/farm/update.sh || true
  ts_serve || true
  NOW="$(date +%H:%M)"; TODAY="$(date +%F)"
  if [[ "$NOW" > "$EXPORT_AT" || "$NOW" == "$EXPORT_AT" ]] && [ "$LAST_EXPORT" != "$TODAY" ]; then
    /opt/farm/export.sh && LAST_EXPORT="$TODAY"
  fi
done
