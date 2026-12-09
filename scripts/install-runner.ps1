# Install (or remove) the TITAN /titan command runner as Windows scheduled tasks
# for the current user. Free and local: no hosting, no new paid service.
#
#   scripts\install-runner.ps1                      # install / update, then start
#   scripts\install-runner.ps1 -RepoDir C:\Users\USER\titan-ai
#   scripts\install-runner.ps1 -Uninstall
#
# Tasks created:
#   "TITAN Command Runner"  at log on + every 5 min (IgnoreNew): starts the runner
#                           if it is not running (so it comes back after a crash
#                           or reboot), restarts on failure, no time limit.
#   "TITAN Runner Watchdog" every 5 min: kills a runner that stopped writing its
#                           heartbeat for 20 min; the first task then restarts it.
# The runner code is copied to %LOCALAPPDATA%\titan-runner\bin so task branches
# and Claude's worktrees can never change the code that is running.
# Needs: gh CLI logged in (gh auth status), git, and the claude CLI logged in to
# execute tasks (without it the runner only watches and reports).
param([string]$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
      [switch]$Uninstall)
$ErrorActionPreference = "Stop"
$home_ = Join-Path $env:LOCALAPPDATA "titan-runner"
$bin = Join-Path $home_ "bin"
$names = @("TITAN Command Runner", "TITAN Runner Watchdog")

if ($Uninstall) {
  foreach ($n in $names) { Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue }
  Set-Content -Path (Join-Path $home_ "stop") -Value (Get-Date -Format o) -ErrorAction SilentlyContinue
  Write-Host "Removed scheduled tasks. Logs and state are kept in $home_."
  return
}

$venv = Join-Path $RepoDir "backend\.venv\Scripts"
$pyw = Join-Path $venv "pythonw.exe"
$py = Join-Path $venv "python.exe"
if (-not (Test-Path $pyw)) { throw "Run scripts\setup.ps1 first (no $pyw)." }
cmd /c "gh auth status >nul 2>&1"
if ($LASTEXITCODE -ne 0) { throw "gh CLI is not logged in. Run: gh auth login --web" }
cmd /c "claude auth status >nul 2>&1"
if ($LASTEXITCODE -ne 0) { Write-Warning "claude CLI missing or not logged in: the runner will only watch and report (observe mode)." }

New-Item -ItemType Directory -Force -Path $bin | Out-Null
Copy-Item (Join-Path $PSScriptRoot "..\backend\titan\ops\commands.py") $bin -Force
Copy-Item (Join-Path $PSScriptRoot "..\backend\titan\ops\runner.py") $bin -Force
Remove-Item (Join-Path $home_ "stop") -ErrorAction SilentlyContinue
$runner = Join-Path $bin "runner.py"

$user = "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user

$runSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
$runAction = New-ScheduledTaskAction -Execute $pyw `
  -Argument "`"$runner`" run --repo `"$RepoDir`" --python `"$py`"" -WorkingDirectory $home_
Register-ScheduledTask -TaskName $names[0] -Action $runAction -Trigger @($logon, $every5) -Settings $runSettings `
  -Principal $principal -Description "TITAN /titan command runner (paper only; polls GitHub every 3 min)" -Force | Out-Null

$wdSettings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 2)
$wdAction = New-ScheduledTaskAction -Execute $pyw -Argument "`"$runner`" watchdog" -WorkingDirectory $home_
Register-ScheduledTask -TaskName $names[1] -Action $wdAction -Trigger $every5 -Settings $wdSettings `
  -Principal $principal -Description "Restarts a hung TITAN command runner" -Force | Out-Null

Start-ScheduledTask -TaskName $names[0]
Start-Sleep -Seconds 8
& $py $runner status | Select-Object -First 25
Write-Host "Installed. Status: python $runner status  |  Pause: $runner pause  |  Remove: scripts\install-runner.ps1 -Uninstall"
