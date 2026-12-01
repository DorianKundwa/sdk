<#
.SYNOPSIS
  Stop the web interface and unload models from RAM.

.DESCRIPTION
  Stops only the server process that launch.ps1 recorded in logs\server.pid,
  then asks Ollama to release each loaded model. Ollama itself is left
  running so the next launch is instant.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\shutdown.ps1
  powershell -ExecutionPolicy Bypass -File scripts\shutdown.ps1 -StopOllama
#>
[CmdletBinding()]
param([switch]$StopOllama)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$pidFile = "$Root\logs\server.pid"

if (Test-Path $pidFile) {
    $serverPid = (Get-Content $pidFile | Select-Object -First 1).Trim()
    if ($serverPid) {
        $proc = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
        if ($proc) {
            # Stop any child processes first, then the recorded PID.
            Get-CimInstance Win32_Process -Filter "ParentProcessId = $serverPid" -ErrorAction SilentlyContinue |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
            Stop-Process -Id $serverPid -Force -ErrorAction SilentlyContinue
            Write-Host "Stopped web server (pid $serverPid)" -ForegroundColor Green
        } else {
            Write-Host "Web server (pid $serverPid) was not running." -ForegroundColor Yellow
        }
    }
    Remove-Item $pidFile -ErrorAction SilentlyContinue
} else {
    Write-Host "No server PID file found (web UI not started by launch.ps1)." -ForegroundColor Yellow
}

# --- Unload models -----------------------------------------------------------
try {
    $models = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/ps" -TimeoutSec 5
    if (-not $models.models) {
        Write-Host "No models were loaded." -ForegroundColor Yellow
    }
    foreach ($model in $models.models) {
        try {
            $body = @{ model = $model.name; keep_alive = 0 } | ConvertTo-Json
            # Short timeout: unloading must never hang the script.
            Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/generate" -Method Post `
                -Body $body -ContentType "application/json" -TimeoutSec 10 | Out-Null
            Write-Host "Unloaded $($model.name) from RAM" -ForegroundColor Green
        } catch {
            Write-Host "Could not unload $($model.name) (it may already be idle)." -ForegroundColor Yellow
        }
    }
} catch {
    Write-Host "Ollama is not responding - nothing to unload." -ForegroundColor Yellow
}

if ($StopOllama) {
    $processes = Get-Process -Name "ollama" -ErrorAction SilentlyContinue
    foreach ($p in $processes) { Stop-Process -Id $p.Id -Force }
    if ($processes) { Write-Host "Stopped Ollama processes." -ForegroundColor Green }
}

Write-Host "Shutdown complete."
