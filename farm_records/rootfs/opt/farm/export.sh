#!/bin/bash
# Nightly copy of all the records to GitHub, on its own branch ("exports"), so Claude can read them for analysis.
# "export.sh weather" sends only exports/weather-latest.json (run every hour).
# It never touches the app or the main branch.
set -u
OPT=/data/options.json
REPO="$(jq -r .github_repo $OPT)"; TOKEN="$(jq -r .github_token $OPT)"
URL="https://x-access-token:${TOKEN}@github.com/${REPO}.git"
W=/data/exportwork
mkdir -p "$W" && cd "$W" || exit 1
[ -d .git ] || git init -q .
git remote remove origin 2>/dev/null; git remote add origin "$URL"
if git -c credential.helper= fetch -q --depth 1 origin exports 2>/dev/null; then git checkout -q -f -B exports FETCH_HEAD
else git checkout -q --orphan exports 2>/dev/null || git checkout -q -B exports; git rm -rqf . 2>/dev/null || true; fi
MODE="${1:-all}"; WHAT="nightly copy"; [ "$MODE" = weather ] && WHAT="weather copy"
python3 /opt/farm/export.py "$W/exports" "$MODE" || exit 1
git add -A exports
if git diff --cached --quiet; then echo "[farm] $WHAT: nothing new"; exit 0; fi
git -c user.name="Farm server" -c user.email="farm@localhost" commit -q -m "$([ "$MODE" = weather ] && echo Weather || echo Records) as of $(date '+%Y-%m-%d %H:%M')"
if git -c credential.helper= push -q origin exports 2>/tmp/push.err; then echo "[farm] $WHAT sent"; exit 0; fi
echo "[farm] $WHAT couldn't be sent: $(sed "s/${TOKEN}/***/g" /tmp/push.err | tail -1)"; exit 1
