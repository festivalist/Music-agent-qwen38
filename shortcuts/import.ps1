# musik launcher - plain import (no LLM).
# Drag & drop folders/files into this window, press Enter.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$musik = Join-Path $root ".venv\Scripts\musik.ps1"
if (-not (Test-Path $musik)) {
    Write-Host "musik is not installed yet. Run: powershell -File setup.ps1" -ForegroundColor Red
    exit 1
}
& $musik import @args
exit $LASTEXITCODE
