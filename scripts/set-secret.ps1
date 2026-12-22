# Store a secret in Windows Credential Manager (service "titan-ai") without
# echoing it or writing it to disk/history. Restart start.ps1 afterwards.
#   scripts\set-secret.ps1 binance_testnet_key
#   scripts\set-secret.ps1 binance_testnet_secret
#   scripts\set-secret.ps1 telegram_bot_token
#   scripts\set-secret.ps1 telegram_chat_id
#   scripts\set-secret.ps1 github_token   (fine-grained, Issues: read-only, this repo only; for /commands panel)
#   scripts\set-secret.ps1 etoro_user_key   (demo account, read scopes only)
param([Parameter(Mandatory=$true)]
      [ValidateSet("binance_testnet_key","binance_testnet_secret","telegram_bot_token","telegram_chat_id",
                   "sahmk_api_key","fred_api_key","alpha_vantage_key","github_token",
                   "etoro_user_key","etoro_api_key","openai_api_key","gemini_api_key","anthropic_api_key")] [string]$Name)
$ErrorActionPreference = "Stop"
$py = Join-Path $PSScriptRoot "..\backend\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run scripts\setup.ps1 first." }
$sec = Read-Host -AsSecureString "Value for $Name"
$plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
$env:TITAN_SECRET_VALUE = $plain
& $py -c "import os, keyring; keyring.set_password('titan-ai', '$Name', os.environ.pop('TITAN_SECRET_VALUE'))"
Remove-Item Env:\TITAN_SECRET_VALUE -ErrorAction SilentlyContinue
$plain = $null
Write-Host "Saved $Name to Windows Credential Manager."
