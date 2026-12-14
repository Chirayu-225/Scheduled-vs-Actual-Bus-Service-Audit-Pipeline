# Windows version of `make demo`: simulate, replay, run.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\demo.ps1
#
# The demo uses its own folder, data\demo, and clears it on each run. It does not touch
# data\static\gtfs.zip or any recorded live feed.

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$dataDir = Join-Path $root "data\demo"

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

if (Test-Path $dataDir) { Remove-Item -Recurse -Force -ErrorAction Stop $dataDir }

foreach ($step in "simulate", "replay", "run") {
    Write-Host "== bus-audit $step"
    & $python -m bus_audit.cli --data-dir $dataDir $step
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Step '$step' failed with exit code $LASTEXITCODE."
        exit $LASTEXITCODE
    }
}

Write-Host ""
Write-Host "Results are in data\demo. To open the dashboard:"
Write-Host '  $env:BUS_AUDIT_DATA_DIR = "data\demo"'
Write-Host "  .\.venv\Scripts\python -m streamlit run src\bus_audit\dashboard\app.py"
