# TITAN CAPITAL AI - one-time setup on Windows 10/11 (PowerShell)
# Creates backend\.venv, installs free open-source dependencies, runs the test suite.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\backend")
$py = $null
foreach ($c in @("py -3.12", "py -3.13", "py -3.11", "python")) {
  try { $v = & cmd /c "$c --version" 2>$null; if ($LASTEXITCODE -eq 0 -and $v -match "3\.(1[1-9])") { $py = $c; break } } catch {}
}
if (-not $py) { throw "Python 3.11+ not found. Install from python.org (free) and re-run." }
Write-Host "Using $py"
if (-not (Test-Path .\.venv\Scripts\python.exe -PathType Leaf)) {
  cmd /c "$py -m venv .venv"
  if ($LASTEXITCODE -ne 0) { throw "Could not create the TITAN Python environment (exit $LASTEXITCODE)." }
}
& .\.venv\Scripts\python.exe -m pip install --upgrade pip -q
if ($LASTEXITCODE -ne 0) { throw "Could not update pip (exit $LASTEXITCODE)." }
& .\.venv\Scripts\python.exe -m pip install -e ".[api,dev]" -q
if ($LASTEXITCODE -ne 0) { throw "Could not install TITAN dependencies (exit $LASTEXITCODE)." }
& .\.venv\Scripts\python.exe -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "TITAN tests failed (exit $LASTEXITCODE)." }
Write-Host "Setup done. Start with: scripts\start.ps1"
