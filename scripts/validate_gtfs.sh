#!/usr/bin/env bash
# Full check of a GTFS zip with the MobilityData GTFS Validator (needs Java 17+).
# Works in Linux, macOS, Git Bash and WSL (WSL can use the Windows java.exe).
# Usage: scripts/validate_gtfs.sh data/output/corrected_gtfs_latest.zip
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Keep all paths relative to the project root: a Windows java.exe cannot read /mnt/c/... paths.
if [ -n "${1:-}" ]; then
  ZIP="$(realpath --relative-to="$ROOT" "$1")"
else
  ZIP="data/output/corrected_gtfs_latest.zip"
fi
cd "$ROOT"

if [ ! -f "$ZIP" ]; then
  echo "No such file: $ZIP" >&2
  exit 1
fi
JAVA="$(command -v java || command -v java.exe || true)"
if [ -z "$JAVA" ]; then
  echo "Java 17+ was not found." >&2
  exit 1
fi

VERSION="${GTFS_VALIDATOR_VERSION:-7.1.0}"
JAR=".cache/gtfs-validator-${VERSION}-cli.jar"
mkdir -p .cache validation_report
if [ ! -f "$JAR" ]; then
  curl -fL -o "$JAR.part" "https://github.com/MobilityData/gtfs-validator/releases/download/v${VERSION}/gtfs-validator-${VERSION}-cli.jar"
  mv "$JAR.part" "$JAR"
fi
"$JAVA" -jar "$JAR" --input "$ZIP" --output_base validation_report
echo "Report: validation_report/report.html"
