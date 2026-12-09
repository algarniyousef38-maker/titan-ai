<#
.SYNOPSIS
  TITAN AI - Phase 1 read-only environment inspection for Windows 10/11.

.DESCRIPTION
  Collects facts needed for the compatibility report. It changes nothing:
  no installs, no service changes, no registry writes, no network calls
  except a TCP probe to localhost ports (PostgreSQL 5432, Redis 6379,
  IB Gateway/TWS 4001/4002/7496/7497).

  It never prints secrets. The Credential Manager check only counts
  entries and tests that the API is reachable; it does not read any
  stored password.

.USAGE
  Open PowerShell (normal user is fine; Administrator gives more detail
  on virtualization), then:

    .\inspect-windows.ps1 | Tee-Object -FilePath titan-env-report.json

  If the current execution policy blocks the script, stop and report the error.
  Review the report before sharing it privately. It includes local tool paths
  and system details.
#>

$ErrorActionPreference = 'SilentlyContinue'

function Get-CmdVersion {
    param([string]$Cmd, [string[]]$VersionArgs = @('--version'))
    $c = Get-Command $Cmd -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $c) { return @{ found = $false } }
    $out = $null
    try { $out = (& $c.Source @VersionArgs 2>&1 | Out-String).Trim() } catch { $out = "error: $($_.Exception.Message)" }
    return @{ found = $true; path = $c.Source; version = $out }
}

function Test-LocalPort {
    param([int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(500, $false)
        if ($ok -and $client.Connected) { return $true } else { return $false }
    } catch { return $false } finally { $client.Close() }
}

$report = [ordered]@{}
$report.generated_at_utc = (Get-Date).ToUniversalTime().ToString('o')
$report.script_version = '1.0.0'

# --- Operating system ---------------------------------------------------
$os = Get-CimInstance Win32_OperatingSystem
$cv = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$report.os = [ordered]@{
    caption        = $os.Caption
    version        = $os.Version
    build          = $os.BuildNumber
    display_version = $cv.DisplayVersion
    release_id     = $cv.ReleaseId
    ubr            = $cv.UBR
    architecture   = $os.OSArchitecture
    edition_id     = $cv.EditionID
    is_1809_or_later = ([int]$os.BuildNumber -ge 17763)
    timezone       = (Get-TimeZone).Id
    locale         = (Get-Culture).Name
    powershell     = $PSVersionTable.PSVersion.ToString()
}

# --- Hardware -----------------------------------------------------------
$cs = Get-CimInstance Win32_ComputerSystem
$cpu = Get-CimInstance Win32_Processor | Select-Object -First 1
$report.hardware = [ordered]@{
    cpu                 = $cpu.Name
    cores               = $cpu.NumberOfCores
    logical_processors  = $cpu.NumberOfLogicalProcessors
    ram_gb              = [math]::Round($cs.TotalPhysicalMemory / 1GB, 1)
    virtualization_firmware_enabled = $cpu.VirtualizationFirmwareEnabled
    slat_supported      = $cpu.SecondLevelAddressTranslationExtensions
    hypervisor_present  = $cs.HypervisorPresent
    disks = @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" | ForEach-Object {
        [ordered]@{ drive = $_.DeviceID; size_gb = [math]::Round($_.Size/1GB,1); free_gb = [math]::Round($_.FreeSpace/1GB,1) }
    })
}

# --- Windows features relevant to Docker/WSL2 ---------------------------
$features = @{}
foreach ($f in 'Microsoft-Windows-Subsystem-Linux','VirtualMachinePlatform','Microsoft-Hyper-V-All','Containers') {
    $st = (Get-WindowsOptionalFeature -Online -FeatureName $f -ErrorAction SilentlyContinue).State
    $features[$f] = if ($st) { "$st" } else { 'unknown (run as Administrator for this check)' }
}
$report.windows_features = $features
$report.wsl = Get-CmdVersion 'wsl.exe' @('--status')

# --- Runtimes and tools -------------------------------------------------
$report.tools = [ordered]@{
    python      = Get-CmdVersion 'python'
    py_launcher = Get-CmdVersion 'py' @('-0p')
    pip         = Get-CmdVersion 'pip'
    node        = Get-CmdVersion 'node'
    npm         = Get-CmdVersion 'npm'
    git         = Get-CmdVersion 'git'
    psql        = Get-CmdVersion 'psql'
    pg_ctl      = Get-CmdVersion 'pg_ctl'
    redis_server = Get-CmdVersion 'redis-server'
    memurai     = Get-CmdVersion 'memurai'
    docker      = Get-CmdVersion 'docker'
    docker_compose = Get-CmdVersion 'docker' @('compose','version')
}

# --- Services -----------------------------------------------------------
$report.services = @(Get-Service | Where-Object {
    $_.Name -match 'postgres|redis|memurai|docker|com.docker|vmcompute|LxssManager'
} | ForEach-Object { [ordered]@{ name = $_.Name; status = "$($_.Status)"; start = "$($_.StartType)" } })

# --- Local ports (TCP probe to 127.0.0.1 only) --------------------------
$report.local_ports = [ordered]@{
    postgres_5432        = Test-LocalPort 5432
    redis_6379           = Test-LocalPort 6379
    ib_gateway_live_4001 = Test-LocalPort 4001
    ib_gateway_paper_4002 = Test-LocalPort 4002
    tws_live_7496        = Test-LocalPort 7496
    tws_paper_7497       = Test-LocalPort 7497
}

# --- IBKR software presence (folders only) ------------------------------
$report.ibkr = [ordered]@{
    tws_folder_exists       = (Test-Path 'C:\Jts')
    ibgateway_folder_exists = (Test-Path 'C:\Jts\ibgateway')
}

# --- Credential Manager reachability (no secrets read) ------------------
$cred = [ordered]@{ cmdkey_available = $false; entries_count = $null; python_keyring = $null }
$cmd = Get-Command cmdkey.exe -ErrorAction SilentlyContinue
if ($cmd) {
    $cred.cmdkey_available = $true
    $lines = (cmdkey.exe /list 2>$null) | Where-Object { $_ -match '^\s*Target:' }
    $cred.entries_count = @($lines).Count
}
$py = Get-Command python -ErrorAction SilentlyContinue
if ($py) {
    $probe = "import importlib.util,sys;s=importlib.util.find_spec('keyring');print('installed' if s else 'not_installed')"
    $cred.python_keyring = (& $py.Source -c $probe 2>&1 | Out-String).Trim()
}
$report.credential_manager = $cred

# --- Network/security posture basics ------------------------------------
$report.security = [ordered]@{
    defender_realtime = (Get-MpComputerStatus).RealTimeProtectionEnabled
    firewall_profiles = @(Get-NetFirewallProfile | ForEach-Object { [ordered]@{ name = $_.Name; enabled = "$($_.Enabled)" } })
    is_admin_session  = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

$report | ConvertTo-Json -Depth 6
