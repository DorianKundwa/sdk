<#
.SYNOPSIS
  One-time setup: create the virtual environment, install dependencies,
  verify Ollama and pull the first model.

.DESCRIPTION
  Nothing is installed system-wide. Packages go into LocalAntigravity\.venv.
  The script stops and explains instead of installing missing system software.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#>
[CmdletBinding()]
param(
    [string]$Model = "qwen2.5-coder:3b",
    [switch]$SkipModel
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Write-Step($text) { Write-Host "`n== $text" -ForegroundColor Cyan }
function Write-Ok($text)   { Write-Host "   OK   $text" -ForegroundColor Green }
function Write-Warn2($text){ Write-Host "   !    $text" -ForegroundColor Yellow }

Write-Step "Checking Python (3.10+ required by google-antigravity)"
$python = $null
foreach ($candidate in @(
    @("-3.12", "-c", "import sys; print(sys.executable)"),
    @("-3.11", "-c", "import sys; print(sys.executable)"),
    @("-3.13", "-c", "import sys; print(sys.executable)"),
    @("-3.10", "-c", "import sys; print(sys.executable)")
)) {
    try {
        $exe = & py $candidate[0] $candidate[1] $candidate[2] 2>$null
        if ($LASTEXITCODE -eq 0 -and $exe) { $python = $exe.Trim(); break }
    } catch { }
}
if (-not $python) {
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe"
    )
    foreach ($path in $candidates) {
        if (Test-Path $path) {
            $ver = & $path -c "import sys; print('%d%d' % sys.version_info[:2])"
            if ([int]$ver -ge 310) { $python = $path; break }
        }
    }
}
if (-not $python) {
    Write-Host "`nPython 3.10+ was not found." -ForegroundColor Red
    Write-Host "Install it from https://www.python.org/downloads/windows/ (tick 'Add python.exe to PATH'), then re-run this script."
    exit 1
}
Write-Ok "Using $python"
& $python -c "import sys; print('   version', sys.version.split()[0])"

Write-Step "Creating virtual environment (.venv)"
if (-not (Test-Path "$Root\.venv\Scripts\python.exe")) {
    & $python -m venv "$Root\.venv"
    if ($LASTEXITCODE -ne 0) { throw "venv creation failed" }
    Write-Ok "created .venv"
} else {
    Write-Ok ".venv already exists"
}

$venvPython = "$Root\.venv\Scripts\python.exe"

Write-Step "Installing Python dependencies"
& $venvPython -m pip install --upgrade pip --quiet
& $venvPython -m pip install -r "$Root\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw "dependency installation failed" }
Write-Ok "dependencies installed"

Write-Step "Checking Ollama"
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) {
    Write-Warn2 "Ollama is not installed."
    Write-Host "   Download it from https://ollama.com/download/windows and run the installer,"
    Write-Host "   then re-run this script. Nothing was installed automatically."
    exit 1
}
Write-Ok ("ollama found: " + (& ollama --version 2>&1 | Select-Object -First 1))

$running = $false
try {
    $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3
    $running = $true
} catch { }
if (-not $running) {
    Write-Warn2 "Ollama is installed but not running."
    Write-Host "   Start it with:  ollama serve    (or launch the Ollama app)"
} else {
    Write-Ok "Ollama server is responding on 127.0.0.1:11434"
}

if (-not $SkipModel -and $running) {
    Write-Step "Ensuring model '$Model' is available"
    $installed = (& ollama list) -join "`n"
    if ($installed -match [regex]::Escape($Model)) {
        Write-Ok "$Model already installed"
    } else {
        Write-Host "   downloading $Model (this needs internet, about 2 GB) ..."
        & ollama pull $Model
        if ($LASTEXITCODE -ne 0) { Write-Warn2 "model download failed - you can retry with: ollama pull $Model" }
        else { Write-Ok "$Model installed" }
    }
} elseif ($SkipModel) {
    Write-Ok "model step skipped"
}

Write-Step "Configuring .env"
if (-not (Test-Path "$Root\.env")) {
    Copy-Item "$Root\.env.example" "$Root\.env"
    Write-Ok "created .env from .env.example"
} else {
    Write-Ok ".env already exists (left untouched)"
}

Write-Step "Running diagnostics"
& $venvPython "$Root\main.py" doctor

Write-Host "`nSetup finished." -ForegroundColor Green
Write-Host "Start the assistant with:  powershell -ExecutionPolicy Bypass -File scripts\launch.ps1"
