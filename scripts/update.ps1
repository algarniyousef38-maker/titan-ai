# Safe local update of TITAN CAPITAL AI (paper mode). Backs up data first, tests, then restarts.
# Usage (PowerShell, from anywhere):  & C:\Users\USER\titan-ai\scripts\update.ps1
# Optional: -Branch feat/hq-arabic-ui   (default: the Arabic UI branch)
# It never prints or copies the owner token, never changes config/risk limits, and never deletes data.
param([string]$Branch = "feat/hq-arabic-ui", [int]$Port = 8766)
$ErrorActionPreference = "Stop"
$root = Resolve-Path (Join-Path $PSScriptRoot "..")
$backend = Join-Path $root "backend"
$py = Join-Path $backend ".venv\Scripts\python.exe"
Set-Location $root

Write-Host "== 1/6 State" -ForegroundColor Cyan
$before = (git rev-parse --short HEAD).Trim()
$prevBranch = (git branch --show-current).Trim()
Write-Host "branch=$prevBranch commit=$before"
if (git status --porcelain) {
  git stash push -u -m "pre-update-$(Get-Date -Format yyyyMMddHHmmss)" | Out-Host
  Write-Host "Local changes were stashed (git stash list to see them)." -ForegroundColor Yellow
}

Write-Host "== 2/6 Stop TITAN on port $Port only" -ForegroundColor Cyan
$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
foreach ($c in $conn) { Stop-Process -Id $c.OwningProcess -Force; Write-Host "stopped PID $($c.OwningProcess)" }
Start-Sleep 2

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
$out = & $py (Join-Path $bk "check.py") (Join-Path $backend "data\titan.db") $db
$out | Tee-Object (Join-Path $bk "before.txt") | Out-Host
if (-not ($out -match "integrity ok")) { throw "Backup integrity check failed; nothing was changed. Backup: $bk" }
Write-Host "backup ok: $bk" -ForegroundColor Green

Write-Host "== 4/6 Fetch $Branch" -ForegroundColor Cyan
$cfgBefore = Get-FileHash (Join-Path $backend "titan\config.py")
git fetch origin $Branch
git checkout $Branch
git merge --ff-only "origin/$Branch"
$after = (git rev-parse --short HEAD).Trim()

Write-Host "== 5/6 Tests" -ForegroundColor Cyan
Set-Location $backend
& $py -m pip install -q -e ".[api,dev]"
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) {
  Write-Host "Tests failed: going back to $prevBranch ($before). Data untouched." -ForegroundColor Red
  Set-Location $root; git checkout $prevBranch
  & (Join-Path $PSScriptRoot "start.ps1") -Port $Port; exit 1
}
$cfgAfter = Get-FileHash (Join-Path $backend "titan\config.py")
if ($cfgBefore.Hash -ne $cfgAfter.Hash) { Write-Host "NOTE: config.py differs between versions (see git diff $before $after -- backend/titan/config.py)" -ForegroundColor Yellow }

Write-Host "== 6/6 Start and verify" -ForegroundColor Cyan
Start-Process powershell -ArgumentList "-NoExit","-File",(Join-Path $PSScriptRoot "start.ps1"),"-Port",$Port
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
  try { $r = Invoke-WebRequest "http://127.0.0.1:$Port/" -UseBasicParsing -TimeoutSec 2; if ($r.Content -match 'id="langAr"') { $ok = $true; break } } catch {}
  Start-Sleep 1
}
$after2 = & $py (Join-Path $bk "check.py") (Join-Path $backend "data\titan.db") $db
$after2 | Set-Content (Join-Path $bk "after.txt")
Write-Host "commit $before -> $after ; Arabic UI served: $ok ; backup: $bk"
Write-Host "before:"; Get-Content (Join-Path $bk "before.txt")
Write-Host "after:";  $after2
