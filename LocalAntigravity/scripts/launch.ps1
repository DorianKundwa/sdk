<#
.SYNOPSIS
  Start the local coding assistant (web UI + Ollama checks).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\launch.ps1
  powershell -ExecutionPolicy Bypass -File scripts\launch.ps1 -StartOllama -Workspace C:\code\myapp
#>
[CmdletBinding()]
param(
    [string]$Workspace,
    [int]$Port = 8765,
    [switch]$StartOllama,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

# Accept the project's own venv or one in the parent folder (shared checkout).
$venvPython = @("$Root\.venv\Scripts\python.exe", "$(Split-Path -Parent $Root)\.venv\Scripts\python.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $venvPython) {
    Write-Host "The virtual environment is missing. Run scripts\setup.ps1 first." -ForegroundColor Red
    exit 1
}

# --- Ollama availability -----------------------------------------------------
function Test-Ollama {
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3
        return $true
    } catch { return $false }
}

if (-not (Test-Ollama)) {
    if ($StartOllama) {
        $ollamaExe = (Get-Command ollama -ErrorAction SilentlyContinue).Source
        if (-not $ollamaExe) {
            Write-Host "Ollama is not installed. Download: https://ollama.com/download/windows" -ForegroundColor Red
            exit 1
        }
        Write-Host "Starting Ollama..." -ForegroundColor Cyan
        Start-Process -FilePath $ollamaExe -ArgumentList "serve" -WindowStyle Hidden
        $ready = $false
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep -Milliseconds 500
            if (Test-Ollama) { $ready = $true; break }
        }
        if (-not $ready) {
            Write-Host "Ollama did not start in time. Run 'ollama serve' manually to see the error." -ForegroundColor Red
            exit 1
        }
    } else {
        Write-Host "Ollama is not running." -ForegroundColor Yellow
        Write-Host "  Start it with:  ollama serve"
        Write-Host "  or re-run:      scripts\launch.ps1 -StartOllama"
        exit 1
    }
}
Write-Host "Ollama: OK" -ForegroundColor Green

# --- Launch the web UI -------------------------------------------------------
$env:ANTIGRAVITY_WEB_PORT = "$Port"
$launchArgs = @("$Root\main.py", "serve")
if ($Workspace) {
    $env:ANTIGRAVITY_WORKSPACE = $Workspace
    Write-Host "Workspace: $Workspace"
}

$logDir = "$Root\logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

# Start-Process with both -WindowStyle Hidden and redirection can block, so use
# the .NET process API directly.
# ShellExecute (the default) starts a detached process that does not inherit
# this console's handles; main.py writes logs\server.out.log itself.
$argString = ($launchArgs | ForEach-Object { '"' + $_ + '"' }) -join ' '

$process = Start-Process -FilePath $venvPython -ArgumentList $argString `
    -WorkingDirectory $Root -WindowStyle Hidden -PassThru

$serverPid = $process.Id
$serverPid | Out-File -FilePath "$logDir\server.pid" -Encoding ascii

$url = "http://127.0.0.1:$Port"
$ready = $false
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $null = Invoke-RestMethod -Uri "$url/api/health" -TimeoutSec 2
        $ready = $true
        break
    } catch { }
}

if (-not $ready) {
    Write-Host "The web server did not answer on $url" -ForegroundColor Red
    Write-Host "Check $logDir\server.err.log for details."
    exit 1
}

Write-Host "Web UI running at $url (pid $serverPid)" -ForegroundColor Green
if (-not $NoBrowser) { Start-Process $url }
