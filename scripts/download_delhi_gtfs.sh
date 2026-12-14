#!/usr/bin/env bash
# Get the Delhi static GTFS.
#  1. Preferred: log in at https://otd.delhi.gov.in, download the static GTFS zip,
#     and save it as data/static/gtfs.zip.
#  2. Fallback (an older public archive, good for testing the loader):
set -euo pipefail
mkdir -p data/static
curl -fL -o data/static/gtfs.zip \
  "https://github.com/transitland/gtfs-archives-not-hosted-elsewhere/raw/master/delhi-bus.zip"
bus-audit check-gtfs data/static/gtfs.zip || true
