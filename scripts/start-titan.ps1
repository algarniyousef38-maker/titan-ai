<#
TITAN CAPITAL AI - one-click local platform on Windows (Docker, PAPER mode only).

Double-click scripts\start-titan.cmd, or run:
  powershell -ExecutionPolicy Bypass -File start-titan.ps1

What it does (each run):
  1. Checks Git and Docker Desktop (installs them with winget if missing; Docker Desktop then
     needs one restart of Windows, after which you run this again).
  2. Clones or fast-forwards the code into %USERPROFILE%\titan-platform (default: main).
     It never touches C:\Users\USER\titan-ai (the native install and its runner).
  3. First run only: writes .env with random PostgreSQL/Redis passwords and an owner token,
     readable only by your Windows account.
  4. Starts app + PostgreSQL + Redis in the background (docker compose), waits for health.
  5. Copies the owner token to the clipboard and opens http://localhost:<Port>/ .
Trading stays PAPER: nothing here can enable live trading or change the risk caps.
#>
param(
  [string]$Dir = (Join-Path $env:USERPROFILE "titan-platform"),
  [string]$Ref = "main",
  [int]$Port = 8780,                       # 8765 = JARVIS, 8766 = native TITAN: both left alone
  [string]$Repo = "https://github.com/algarniyousef38-maker/titan-ai.git"
)
$ErrorActionPreference = "Continue"        # PowerShell 5.1: native stderr must not abort the script

function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
function Fail($m) { Write-Host "ERROR: $m" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
function Have($c) { [bool](Get-Command $c -ErrorAction SilentlyContinue) }
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function New-Secret([int]$n) {
  $chars = [char[]]"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
  $bytes = New-Object byte[] $n
  $rng = [Security.Cryptography.RandomNumberGenerator]::Create(); $rng.GetBytes($bytes); $rng.Dispose()
  -join ($bytes | ForEach-Object { $chars[$_ % $chars.Length] })
}

# ---- 1. prerequisites
Say "Checking Git and Docker"
if (-not (Have git)) {
  if (-not (Have winget)) { Fail "Git is missing. Install it from https://git-scm.com/download/win and run again." }
  winget install -e --id Git.Git --silent --accept-package-agreements --accept-source-agreements | Out-Host
  Refresh-Path
  if (-not (Have git)) { Fail "Git was installed; close this window and run start-titan again." }
}
if (-not (Have docker)) {
  $dd = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
  if (Test-Path $dd) { $env:Path += ";$dd" }
}
if (-not (Have docker)) {
  if (-not (Have winget)) { Fail "Docker Desktop is missing. Install it from https://www.docker.com/products/docker-desktop/ and run again." }
  Say "Installing Docker Desktop (one-time; Windows asks for administrator approval)"
  winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements | Out-Host
  Fail "Docker Desktop was installed. Restart Windows once, open Docker Desktop, accept its terms, then run start-titan again."
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
  Say "Starting Docker Desktop"
  $exe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
  if (Test-Path $exe) { Start-Process $exe }
  $ok = $false
  for ($i = 0; $i -lt 60; $i++) { Start-Sleep 3; docker info *> $null; if ($LASTEXITCODE -eq 0) { $ok = $true; break } }
  if (-not $ok) { Fail "Docker engine did not start. Open Docker Desktop, wait until it says 'Engine running', then run again." }
}

# ---- 2. code
Say "Code ($Ref) in $Dir"
if (Test-Path (Join-Path $Dir ".git")) {
  $dirty = git -C $Dir status --porcelain --untracked-files=no 2>$null
  if ($dirty) { Fail "$Dir has local changes; not overwriting them." }
  git -C $Dir fetch --quiet origin 2>&1 | Out-Null
  git -C $Dir checkout --quiet $Ref 2>&1 | Out-Null
  if ($LASTEXITCODE -ne 0) { Fail "Could not switch to $Ref." }
  git -C $Dir pull --quiet --ff-only origin $Ref 2>&1 | Out-Null
} else {
  git clone --quiet $Repo $Dir 2>&1 | Out-Host
  if ($LASTEXITCODE -ne 0) { Fail "git clone failed (internet connection?)." }
  git -C $Dir checkout --quiet $Ref 2>&1 | Out-Null
}
Write-Host ("    at " + (git -C $Dir log --oneline -1))
Set-Location $Dir

# ---- 3. secrets (first run only)
$envFile = Join-Path $Dir ".env"
if (-not (Test-Path $envFile)) {
  Say "Creating .env with random secrets"
  $vals = @{
    "TITAN_ALLOWED_HOSTS" = "localhost"; "TITAN_DOMAIN" = "localhost"
    "TITAN_SECRET_OWNER_TOKEN" = (New-Secret 48)
    "POSTGRES_PASSWORD" = (New-Secret 40); "REDIS_PASSWORD" = (New-Secret 40)
  }
  $lines = foreach ($l in Get-Content (Join-Path $Dir ".env.example")) {
    $k = ($l -split "=", 2)[0]
    if ($vals.ContainsKey($k)) { "$k=$($vals[$k])" } else { $l }
  }
  $lines += "TITAN_PUBLISH=127.0.0.1:$Port"
  # UTF-8 without BOM and LF endings, so docker compose reads the first key correctly
  [IO.File]::WriteAllText($envFile, (($lines -join "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
  icacls $envFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" *> $null
}
$token = ((Get-Content $envFile | Where-Object { $_ -like "TITAN_SECRET_OWNER_TOKEN=*" }) -split "=", 2)[1]
$pub = ((Get-Content $envFile | Where-Object { $_ -like "TITAN_PUBLISH=*" }) -split "=", 2)[1]
if ($pub) { $Port = [int]($pub -split ":")[-1] }

# ---- 4. containers
Say "Starting TITAN (app + PostgreSQL + Redis) in the background - first run builds the image (a few minutes)"
docker compose up -d --build 2>&1 | Out-Host
if ($LASTEXITCODE -ne 0) { Fail "docker compose failed; see the messages above." }
Say "Waiting for health on port $Port"
$healthy = $false
for ($i = 0; $i -lt 80; $i++) {
  try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 4
    if ($h.ok) { $healthy = $true; break }
  } catch { }
  Start-Sleep 3
}
if (-not $healthy) { Fail "TITAN did not become healthy. Logs: docker compose -f `"$Dir\docker-compose.yml`" logs app" }

# ---- 5. open
$url = "http://localhost:$Port/"
try { Set-Clipboard -Value $token; $clip = "(copied to clipboard)" } catch { $clip = "" }
Write-Host ""
Write-Host " TITAN CAPITAL AI is running - PAPER MODE (live trading disabled)" -ForegroundColor Green
Write-Host " Open:        $url"
Write-Host " Owner token: $token $clip"
Write-Host " Stop:        docker compose -f `"$Dir\docker-compose.yml`" stop"
Write-Host ""
Start-Process $url
