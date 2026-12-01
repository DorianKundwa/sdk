<#
.SYNOPSIS
  Model management wrapper.

.EXAMPLE
  scripts\models.ps1                 # list models
  scripts\models.ps1 -Pull qwen2.5-coder:7b
  scripts\models.ps1 -Use qwen2.5-coder:3b
  scripts\models.ps1 -Info qwen2.5-coder:3b
  scripts\models.ps1 -Remove some-model
  scripts\models.ps1 -Benchmark
#>
[CmdletBinding()]
param(
    [string]$Pull,
    [string]$Use,
    [string]$Info,
    [string]$Remove,
    [switch]$Yes,
    [switch]$Benchmark
)

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent $PSScriptRoot
$venvPython = @("$Root\.venv\Scripts\python.exe", "$(Split-Path -Parent $Root)\.venv\Scripts\python.exe") |
    Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $venvPython) {
    Write-Host "Run scripts\setup.ps1 first." -ForegroundColor Red
    exit 1
}

$args = @("$Root\main.py", "models")
if ($Pull)      { $args += @("--pull", $Pull) }
if ($Use)       { $args += @("--use", $Use) }
if ($Info)      { $args += @("--info", $Info) }
if ($Remove)    { $args += @("--rm", $Remove); if ($Yes) { $args += "--yes" } }
& $venvPython @args

if ($Benchmark) {
    & $venvPython "$Root\main.py" bench
}
