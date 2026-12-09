# Update an existing paper installation after stopping TITAN normally.
# Usage (PowerShell, from anywhere):  & C:\Users\USER\titan-ai\scripts\update.ps1
# Optional: -Branch main   (default: the approved paper branch)
# It never prints or copies the owner token, never changes config/risk limits, and never deletes data.
param([string]$Branch = "main", [int]$Port = 8766)
$ErrorActionPreference = "Stop"
# Windows PowerShell 5.1 turns any stderr line of a native command (git prints progress there)
# into a terminating error under "Stop". Run git through this helper and check the exit code instead.
# (Named Invoke-Git, not "Git": PowerShell names are case-insensitive and a "Git" function would call itself.)
function Invoke-Native([string]$exe, [string[]]$argv, [switch]$AllowFail) {
  $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
  try { $out = & $exe @argv 2>&1 | ForEach-Object { "$_" } } finally { $ErrorActionPreference = $old }
  if ($LASTEXITCODE -ne 0 -and -not $AllowFail) { throw "$exe $($argv -join ' ') failed: $($out -join "`n")" }
  $out }
function Invoke-Git { Invoke-Native "git" $args }
function StartTitan { Start-Process powershell -ArgumentList "-NoExit","-File",(Join-Path $PSScriptRoot "start.ps1"),"-Port",$Port }
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
$backend = Join-Path $root "backend"
$py = Join-Path $backend ".venv\Scripts\python.exe"
Set-Location $root

Write-Host "== 1/6 State" -ForegroundColor Cyan
$before = (Invoke-Git rev-parse --short HEAD).Trim()
$prevBranch = (Invoke-Git branch --show-current).Trim()
Write-Host "branch=$prevBranch commit=$before"
if (Invoke-Git status --porcelain) {
  throw "The worktree contains local changes. Save them before updating."
}
if (-not (Test-Path (Join-Path $backend "data\titan.db") -PathType Leaf)) {
  throw "No existing TITAN database found. Use setup.ps1 and start.ps1 for a new installation."
}

Write-Host "== 2/6 Check that TITAN is stopped" -ForegroundColor Cyan
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
  throw "Port $Port is in use. Stop TITAN normally and verify the port is free before updating."
}

Write-Host "== 3/6 Backup" -ForegroundColor Cyan
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss")
$bk = Join-Path $env:USERPROFILE "titan-backups\$stamp"
New-Item -ItemType Directory -Force $bk | Out-Null
Copy-Item (Join-Path $backend "data") (Join-Path $bk "data") -Recurse
Copy-Item (Join-Path $backend "titan\config.py") $bk
$db = Join-Path $bk "data\titan.db"
$check = @"
import sqlite3,sys,json
live=sqlite3.connect(sys.argv[1]); bk=sqlite3.connect(sys.argv[2])
print('integrity', bk.execute('PRAGMA integrity_check').fetchone()[0])
for t in ('orders','decisions','equity_curve'):
    print(t, live.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0])
r=live.execute('SELECT cash,positions FROM paper_book').fetchall(); print('paper_book', json.dumps(r))
k=live.execute("SELECT v FROM kv WHERE k='kill_switch'").fetchone(); print('kill_switch', k[0] if k else None)
"@
$check | Set-Content (Join-Path $bk "check.py") -Encoding utf8
$out = Invoke-Native $py @((Join-Path $bk "check.py"), (Join-Path $backend "data\titan.db"), $db)
$out | Tee-Object (Join-Path $bk "before.txt") | Out-Host
if (-not ($out -match "integrity ok")) { throw "Backup integrity check failed; nothing was changed. Backup: $bk" }
Write-Host "backup ok: $bk" -ForegroundColor Green

Write-Host "== 4/6 Fetch $Branch" -ForegroundColor Cyan
$cfgBefore = Get-FileHash (Join-Path $backend "titan\config.py")
Invoke-Git fetch origin $Branch | Out-Host
Invoke-Git checkout $Branch | Out-Host
Invoke-Git merge --ff-only "origin/$Branch" | Out-Host
$after = (Invoke-Git rev-parse --short HEAD).Trim()

Write-Host "== 5/6 Tests" -ForegroundColor Cyan
Set-Location $backend
Invoke-Native $py @("-m","pip","install","-q","-e",".[api,dev]") | Out-Host
Invoke-Native $py @("-m","pytest","-q") -AllowFail | Out-Host
if ($LASTEXITCODE -ne 0) {
  Write-Host "Tests failed: going back to $prevBranch ($before). Data untouched." -ForegroundColor Red
  Set-Location $root; Invoke-Git checkout $prevBranch | Out-Host
  StartTitan; exit 1
}
$cfgAfter = Get-FileHash (Join-Path $backend "titan\config.py")
if ($cfgBefore.Hash -ne $cfgAfter.Hash) { Write-Host "NOTE: config.py differs between versions (see git diff $before $after -- backend/titan/config.py)" -ForegroundColor Yellow }

Write-Host "== 6/6 Start and verify" -ForegroundColor Cyan
StartTitan
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
  try { $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 2; if ($r.Content -match 'id="mode">PAPER</span>') { $ok = $true; break } } catch {}
  Start-Sleep 1
}
$after2 = Invoke-Native $py @((Join-Path $bk "check.py"), (Join-Path $backend "data\titan.db"), $db)
$after2 | Set-Content (Join-Path $bk "after.txt")
Write-Host "commit $before -> $after ; paper dashboard served: $ok ; backup: $bk"
Write-Host "before:"; Get-Content (Join-Path $bk "before.txt")
Write-Host "after:";  $after2
if (-not $ok) { throw "The paper dashboard did not respond. Backup: $bk" }
