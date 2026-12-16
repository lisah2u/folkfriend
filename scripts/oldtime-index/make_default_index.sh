#!/usr/bin/env bash
# Build the merged (thesession + Tune Archive) index and install it as the
# default for both the web app (app/public/res/) and the folkfriend CLI
# (~/.folkfriend/). Run from anywhere; needs abc2midi and py_midicsv.
#
#   scripts/oldtime-index/make_default_index.sh [path/to/all-abcs.txt] [path/to/thesession-index.json]
#
# Defaults: ~/code/tunearch-corpus/all-abcs.txt, and the original index
# downloaded from folkfriend-app-data.web.app.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ABC="${1:-$HOME/code/tunearch-corpus/all-abcs.txt}"
SESSION_JSON="${2:-}"
WORK="$HERE/out"
mkdir -p "$WORK"

if [[ -z "$SESSION_JSON" ]]; then
    SESSION_JSON="$WORK/thesession.json"
    [[ -f "$SESSION_JSON" ]] || curl -fsSL -o "$SESSION_JSON" \
        https://folkfriend-app-data.web.app/folkfriend-non-user-data.json
fi

cd "$HERE"
python records_from_abc_file.py "$ABC" "$WORK/tunearch-records.json"
python build_index.py "$WORK/tunearch-records.json" "$WORK/tunearch"
python merge_indexes.py "$WORK/merged" thesession="$SESSION_JSON" tunearch="$WORK/tunearch/folkfriend-non-user-data.json"

mkdir -p "$REPO/app/public/res" "$HOME/.folkfriend"
cp "$WORK/merged/folkfriend-non-user-data.json" "$WORK/merged/nud-meta.json" "$REPO/app/public/res/"
cp "$WORK/merged/folkfriend-non-user-data.json" "$HOME/.folkfriend/"
echo "Installed merged index in app/public/res/ and ~/.folkfriend/"
