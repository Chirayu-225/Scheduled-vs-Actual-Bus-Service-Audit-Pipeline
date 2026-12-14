#!/usr/bin/env bash
# Get the Delhi static GTFS. Works in Linux, macOS, Git Bash and WSL.
#  1. Preferred: log in at https://otd.delhi.gov.in, download the static GTFS zip,
#     and save it as data/static/gtfs.zip.
#  2. Fallback (an older public archive, good for testing the loader): run this script.
# An existing data/static/gtfs.zip is kept. Use --force to replace it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

URL="https://github.com/transitland/gtfs-archives-not-hosted-elsewhere/raw/master/delhi-bus.zip"
OUT="data/static/gtfs.zip"

if [ -f "$OUT" ] && [ "${1:-}" != "--force" ]; then
  echo "$OUT already exists. Run with --force to replace it." >&2
  exit 1
fi

mkdir -p data/static
# download to a temporary name, so a failed download never leaves a broken gtfs.zip
trap 'rm -f "$OUT.part"' EXIT
curl -fL -o "$OUT.part" "$URL"
if [ "$(head -c 2 "$OUT.part")" != "PK" ]; then
  echo "The download is not a zip file: $URL" >&2
  exit 1
fi
mv "$OUT.part" "$OUT"
echo "Saved $OUT ($(wc -c < "$OUT") bytes)"

# find bus-audit: on PATH, in a Linux/macOS venv, or in a Windows venv
for candidate in "$(command -v bus-audit || true)" .venv/bin/bus-audit .venv/Scripts/bus-audit.exe; do
  if [ -n "$candidate" ] && [ -x "$candidate" ]; then
    "$candidate" check-gtfs "$OUT"
    exit
  fi
done
echo "bus-audit was not found, so the feed was not checked." >&2
