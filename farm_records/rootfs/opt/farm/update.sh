#!/bin/bash
# Picks up approved changes from GitHub: a new version of the app, and any new data files in imports/.
set -u
OPT=/data/options.json
REPO="$(jq -r .github_repo $OPT)"; BR="$(jq -r .github_branch $OPT)"; TOKEN="$(jq -r .github_token $OPT)"
URL="https://x-access-token:${TOKEN}@github.com/${REPO}.git"
cd /data/repo
if [ ! -d .git ]; then
  git init -q . && git remote add origin "$URL"
fi
git remote set-url origin "$URL"
git -c credential.helper= fetch -q --depth 1 origin "$BR" 2>/tmp/fetch.err || { echo "[farm] can't reach GitHub: $(sed "s/${TOKEN}/***/g" /tmp/fetch.err | tail -1)"; exit 1; }
NEW="$(git rev-parse FETCH_HEAD)"; OLD="$(cat /data/deployed 2>/dev/null || true)"
[ "$NEW" = "$OLD" ] && exit 0
git checkout -q -f FETCH_HEAD
# the app
APPTREE="$(git rev-parse FETCH_HEAD:app 2>/dev/null || true)"
if [ -f app/index.html ] && [ "$APPTREE" != "$(cat /data/deployed-app 2>/dev/null)" ]; then
  rm -rf /data/www.new && cp -r app /data/www.new
  sed -i "s/const VERSION = \"[^\"]*\"/const VERSION = \"fr-${NEW:0:12}\"/" /data/www.new/sw.js
  rm -rf /data/www.old && mv /data/www /data/www.old && mv /data/www.new /data/www && rm -rf /data/www.old
  echo "$APPTREE" > /data/deployed-app
  echo "[farm] new version of the app is live"
fi
# new data: each file in imports/ is loaded once
touch /data/imported
for f in imports/*.json; do
  [ -e "$f" ] || continue
  sum="$(sha1sum "$f" | cut -c1-40)"
  grep -q "$sum" /data/imported && continue
  python3 /opt/farm/import.py "$f" && echo "$sum $f $(date +%F)" >> /data/imported
done
echo "$NEW" > /data/deployed
echo "[farm] now running version ${NEW:0:7}: $(git log -1 --format=%s)"
