<#
.SYNOPSIS
  Collect a full diagnostic report for the local AI environment.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\diagnostics.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Section($name) { Write-Host "`n=== $name" -ForegroundColor Cyan }

Section "Hardware and OS"
$cs = Get-CimInstance Win32_ComputerSystem
$cpu = Get-CimInstance Win32_Processor
Write-Host ("Machine     : {0} {1}" -f $cs.Manufacturer, $cs.Model)
Write-Host ("CPU         : {0}" -f $cpu.Name)
Write-Host ("Cores       : {0} physical / {1} logical" -f $cpu.NumberOfCores, $cpu.NumberOfLogicalProcessors)
Write-Host ("RAM         : {0:N1} GB total" -f ($cs.TotalPhysicalMemory / 1GB))
$os = Get-CimInstance Win32_OperatingSystem
Write-Host ("Free RAM    : {0:N1} GB" -f ($os.FreePhysicalMemory / 1MB))
Write-Host ("OS          : {0}" -f $os.Caption)
$disk = Get-PSDrive C
Write-Host ("Disk C:     : {0:N1} GB free" -f ($disk.Free / 1GB))

Section "Python environment"
$venvPython = @("$Root\.venv\Scripts\python.exe", "$(Split-Path -Parent $Root)\.venv\Scripts\python.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if ($venvPython) {
    & $venvPython --version
    & $venvPython -m pip show google-antigravity 2>$null | Select-String "Version|Name"
} else {
    Write-Host "No .venv found - run scripts\setup.ps1" -ForegroundColor Yellow
}

Section "Ollama"
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if ($ollama) {
    & ollama --version
    try {
        $version = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 3
        Write-Host ("Server      : responding (v{0})" -f $version.version) -ForegroundColor Green
        Write-Host "`nInstalled models:"
        & ollama list
        $ps = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/ps" -TimeoutSec 3
        if ($ps.models) {
            Write-Host "`nLoaded in RAM:"
            foreach ($m in $ps.models) {
                Write-Host ("  {0}  {1:N2} GB" -f $m.name, ($m.size / 1GB))
            }
        } else {
            Write-Host "`nNothing loaded in RAM (good - models are unloaded when idle)."
        }
    } catch {
        Write-Host "Server      : NOT RESPONDING" -ForegroundColor Red
        Write-Host "  Fix: run 'ollama serve' or launch the Ollama app." -ForegroundColor Yellow
    }
} else {
    Write-Host "Ollama is not installed. https://ollama.com/download/windows" -ForegroundColor Red
}

Section "Web UI"
try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:8765/api/health" -TimeoutSec 2
    Write-Host ("Running: model={0} permission={1}" -f $health.model, $health.permission) -ForegroundColor Green
} catch {
    Write-Host "Web UI not running (start it with scripts\launch.ps1)"
}

Section "Antigravity IDE"
$idePath = "$env:LOCALAPPDATA\Programs\Antigravity IDE\resources\app\product.json"
if (Test-Path $idePath) {
    $product = Get-Content $idePath -Raw | ConvertFrom-Json
    Write-Host ("Installed   : Antigravity IDE {0}" -f $product.ideVersion)
} else {
    Write-Host "Antigravity IDE not found in the default location."
}

Section "Application self-check"
if (Test-Path $venvPython) {
    & $venvPython "$Root\main.py" doctor
}

Write-Host "`nDiagnostics complete." -ForegroundColor Green
