# Record the live Delhi feed into data\bronze for hours or days.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\record.ps1 [-Raw] [-Url <feed url>]
#
# The API key is read from .env (BUS_AUDIT_API_KEY=...). It is sent in the x-api-key header and is
# never printed or logged. Output: data\bronze (Parquet), data\logs\poll.log (rotating).
# -Raw also keeps the raw payloads in data\raw (.pbstream, about 76 MB per hour) so you can replay them.
# If the process exits by itself, the script restarts it after 30 s. Press Ctrl+C to stop.
# Keep the computer awake while recording: a sleeping laptop records nothing.

param(
    [switch]$Raw,
    [string]$Url
)

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) {
    Write-Host "No .env file. Copy .env.example to .env and set BUS_AUDIT_API_KEY."
    exit 1
}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') {
        $value = $Matches[2].Trim('"', "'")
        [Environment]::SetEnvironmentVariable($Matches[1], $value, "Process")
    }
}
if (-not $env:BUS_AUDIT_API_KEY) {
    Write-Host "BUS_AUDIT_API_KEY is empty in .env."
    exit 1
}
if (-not $env:BUS_AUDIT_POLL_SECONDS) { $env:BUS_AUDIT_POLL_SECONDS = "30" }

$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) { $python = "python" }

$pollArgs = @("-m", "bus_audit.cli", "poll")
if ($Url) { $pollArgs += @("--url", $Url) }
if ($Raw) { $pollArgs += "--record" }

while ($true) {
    & $python @pollArgs
    Write-Host "bus-audit poll exited with code $LASTEXITCODE. Restarting in 30 s (Ctrl+C to stop)."
    Start-Sleep -Seconds 30
}
