#!/usr/bin/env bash
# Full check of a GTFS zip with the MobilityData GTFS Validator (needs Java 17+).
# Usage: scripts/validate_gtfs.sh data/output/corrected_gtfs_latest.zip
set -euo pipefail
ZIP="${1:-data/output/corrected_gtfs_latest.zip}"
VERSION="${GTFS_VALIDATOR_VERSION:-7.1.0}"
JAR=".cache/gtfs-validator-${VERSION}-cli.jar"
mkdir -p .cache validation_report
if [ ! -f "$JAR" ]; then
  curl -fL -o "$JAR" "https://github.com/MobilityData/gtfs-validator/releases/download/v${VERSION}/gtfs-validator-${VERSION}-cli.jar"
fi
java -jar "$JAR" --input "$ZIP" --output_base validation_report
echo "Report: validation_report/report.html"
