# musik setup: virtual environment, dependencies, config bootstrap,
# and two desktop shortcuts (with / without LLM).
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
Set-Location $root

Write-Host "== musik setup ==" -ForegroundColor Cyan

# ---------------------------------------------------------------- venv
if (Test-Path ".venv\Scripts\python.exe") {
    Write-Host "venv already exists, reusing it."
} else {
    Write-Host "Creating virtual environment (.venv)..."
    python -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        # Fallback: uv (handles broken ensurepip installs and can pick a
        # compatible Python automatically).
        $uv = Get-Command uv -ErrorAction SilentlyContinue
        if (-not $uv) { throw "python -m venv failed and uv is not available." }
        Write-Host "python -m venv failed; falling back to uv..." -ForegroundColor Yellow
        uv venv .venv
        if ($LASTEXITCODE -ne 0) { throw "uv venv failed." }
    }
}
$py = Join-Path $root ".venv\Scripts\python.exe"

# ---------------------------------------------------------------- deps
Write-Host "Installing dependencies (beets + plugins)..."
$uv = Get-Command uv -ErrorAction SilentlyContinue
$installed = $false

if ($uv) {
    # Fast path: uv.
    & uv pip install -e ".[dev]" --python $py 2>$null
    if ($LASTEXITCODE -eq 0) { $installed = $true }
}
if (-not $installed) {
    # Standard path: pip editable install.
    & $py -m pip install --upgrade pip 2>$null | Out-Null
    & $py -m pip install -e ".[dev]" 2>$null
    if ($LASTEXITCODE -eq 0) { $installed = $true }
}
if (-not $installed) {
    # Last resort (e.g. sandboxes that block PEP 660 builds): install the
    # dependencies only and link the package via a .pth file + console shim.
    Write-Host "Editable build blocked; using dependency-only install + .pth link..." -ForegroundColor Yellow
    $deps = @("beets", "discogs-client>=2.0", "mutagen", "requests", "pyperclip", "rich", "pytest")
    if ($uv) { & uv pip install @deps --python $py } else { & $py -m pip install @deps }
    if ($LASTEXITCODE -ne 0) { throw "dependency installation failed." }

    $sitePackages = & $py -c "import sysconfig; print(sysconfig.get_paths()['purelib'])"
    $pthFile = Join-Path $sitePackages "musik-repo.pth"
    Set-Content -Path $pthFile -Value $root -Encoding ASCII
    $shim = Join-Path $root ".venv\Scripts\musik.ps1"
    @'
param([Parameter(ValueFromRemainingArguments = $true)] [string[]]$MusicArgs)
$python = Join-Path $PSScriptRoot "python.exe"
& $python -m musik @MusicArgs
exit $LASTEXITCODE
'@ | Set-Content -Path $shim -Encoding UTF8
    Write-Host "Created $pthFile and $shim" -ForegroundColor Cyan
}

# ---------------------------------------------------------------- config
if (-not (Test-Path "config.yaml")) {
    Copy-Item "config.example.yaml" "config.yaml"
    Write-Host "Created config.yaml from config.example.yaml." -ForegroundColor Cyan
}

# Inject the Discogs token from discogs_token.json if still a placeholder.
$cfgText = Get-Content "config.yaml" -Raw
if ($cfgText -match "PASTE_DISCOGS_TOKEN_HERE") {
    if (Test-Path "discogs_token.json") {
        $token = (Get-Content "discogs_token.json" -Raw | ConvertFrom-Json).token
        if ($token) {
            $cfgText = $cfgText -replace "PASTE_DISCOGS_TOKEN_HERE", $token
            Set-Content -Path "config.yaml" -Value $cfgText -Encoding UTF8
            Write-Host "Discogs token written into config.yaml." -ForegroundColor Cyan
        }
    } else {
        Write-Host "NOTE: discogs.token in config.yaml is still a placeholder." -ForegroundColor Yellow
        Write-Host "      Edit config.yaml and paste your Discogs access token."
    }
}

# ---------------------------------------------------------------- shortcuts
$desktop = [Environment]::GetFolderPath("Desktop")
$wshell = New-Object -ComObject WScript.Shell
$shortcuts = @(
    @{ Name = "Musik Import";        Script = "shortcuts\import.ps1" },
    @{ Name = "Musik Import + LLM";  Script = "shortcuts\import-llm.ps1" }
)
foreach ($s in $shortcuts) {
    $lnkPath = Join-Path $desktop ($s.Name + ".lnk")
    $lnk = $wshell.CreateShortcut($lnkPath)
    $lnk.TargetPath = "powershell.exe"
    $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$root\$($s.Script)`""
    $lnk.WorkingDirectory = $root
    $lnk.Description = "musik: drag & drop music folders to import into the beets library"
    $lnk.Save()
    Write-Host "Desktop shortcut: $($s.Name)" -ForegroundColor Cyan
}

Write-Host ""
Write-Host "== done ==" -ForegroundColor Green
Write-Host "Verify with:  .venv\Scripts\python.exe -m musik doctor"
Write-Host "Import with:  .venv\Scripts\python.exe -m musik import   (or the desktop shortcuts)"
