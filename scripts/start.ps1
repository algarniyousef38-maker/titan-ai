# Start TITAN CAPITAL AI (paper mode) and open the command center.
param([int]$Port = 8765, [int]$Every = 60)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\backend")
if (-not (Test-Path .venv)) { & (Join-Path $PSScriptRoot "setup.ps1") }
Start-Job -ScriptBlock { param($p) Start-Sleep 6; Start-Process "http://127.0.0.1:$p/" } -ArgumentList $Port | Out-Null
& .\.venv\Scripts\python.exe -m titan --port $Port --every $Every --data (Join-Path (Get-Location) "data")
