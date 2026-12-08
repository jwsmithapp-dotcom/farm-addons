#!/bin/bash
# Run a background-imagery request from the app repo (requests/*imagery*.json) and send the pictures to GitHub
# on the "imagery" branch, for Claude to fit into the app. Runs once per request file.
set -u
OPT=/data/options.json
REPO="$(jq -r .github_repo $OPT)"; TOKEN="$(jq -r .github_token $OPT)"
URL="https://x-access-token:${TOKEN}@github.com/${REPO}.git"
REQ="$1"; NAME="$(basename "$REQ" .json)"
W=/data/imagerywork; rm -rf "$W" && mkdir -p "$W" && cd "$W" || exit 1
echo "[farm] making map imagery for $NAME (a few minutes)…"
python3 /opt/farm/imagery.py "$REQ" "$W/imagery/$NAME" || { echo "[farm] imagery failed"; exit 1; }
git init -q . && git remote add origin "$URL"
if git -c credential.helper= fetch -q --depth 1 origin imagery 2>/dev/null; then git checkout -q -f -B imagery FETCH_HEAD; mkdir -p imagery; else git checkout -q --orphan imagery; fi
git add -A imagery && git -c user.name="Farm server" -c user.email="farm@localhost" commit -q -m "Map imagery: $NAME"
git -c credential.helper= push -q origin imagery 2>/tmp/push.err && echo "[farm] imagery sent to GitHub (branch imagery)" \
  || { echo "[farm] couldn't send imagery: $(sed "s/${TOKEN}/***/g" /tmp/push.err | tail -1)"; exit 1; }
