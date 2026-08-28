# musik launcher - import WITH LLM assist for ambiguous matches.
# Needs an API key in the environment (default: MUSIK_LLM_API_KEY, or the
# api_key_env value from config.yaml). Without a key it falls back to a
# normal import instead of blocking.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path (Join-Path $root "config.yaml"))) {
    Write-Host "config.yaml not found. Run: powershell -File setup.ps1" -ForegroundColor Red
    exit 1
}

# Find the musik console entry point (proper install or sandbox shim).
$musik = Join-Path $root ".venv\Scripts\musik.exe"
if (-not (Test-Path $musik)) { $musik = Join-Path $root ".venv\Scripts\musik.ps1" }
if (-not (Test-Path $musik)) {
    Write-Host "musik is not installed yet. Run: powershell -File setup.ps1" -ForegroundColor Red
    exit 1
}

# Determine the env var name for the LLM key (default MUSIK_LLM_API_KEY).
$keyEnv = "MUSIK_LLM_API_KEY"
$cfg = Get-Content (Join-Path $root "config.yaml") -Raw
if ($cfg -match "api_key_env:\s*(\S+)") { $keyEnv = $Matches[1] }

if (-not (Get-Item "Env:$keyEnv" -ErrorAction SilentlyContinue)) {
    Write-Host "NOTE: ``${keyEnv}'' is not set - importing WITHOUT LLM assist." -ForegroundColor Yellow
    Write-Host "      Set it to use the LLM, e.g.:  setx ${keyEnv} sk-..."
    & $musik import @args
} else {
    & $musik import --llm @args
}
exit $LASTEXITCODE
