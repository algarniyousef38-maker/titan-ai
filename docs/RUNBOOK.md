# TITAN CAPITAL AI — Windows runbook (paper mode)

All commands run in PowerShell from `C:\Users\USER\titan-ai`. Live trading, withdrawals and transfers are not
available in this build; nothing below can enable them.

| Task | How |
|---|---|
| First install | `scripts\setup.ps1` (creates `backend\.venv`, installs `backend[api,dev]`) |
| Start | `scripts\start.ps1` → opens http://127.0.0.1:8766 (loopback only). Keep the window open; closing it stops TITAN. |
| Log in | Paste the owner token. It is stored in Windows Credential Manager (service `titan-ai`, key `owner_token`). |
| Owner token to a file (optional) | `$py='backend\.venv\Scripts\python.exe'; & $py -c "import keyring,pathlib; pathlib.Path(r'C:\Users\USER\Desktop\TITAN-Owner-Token.txt').write_text(keyring.get_password('titan-ai','owner_token'))"; icacls C:\Users\USER\Desktop\TITAN-Owner-Token.txt /inheritance:r /grant:r "$($env:USERNAME):(R,W)"` — delete the file after use. |
| Rotate token | Stop TITAN, `cd backend; .venv\Scripts\python.exe -m titan --rotate-token`, start again. |
| Emergency stop | Dashboard red button (optionally "flatten" to close paper positions). Survives restarts. |
| Release emergency stop | Dashboard → release → re-enter owner token. Owner only. |
| Stop | Ctrl+C in the TITAN window. State (book, orders, kill switch, ledgers) is in `backend\data\titan.db` and is restored on start. |
| Update | Stop, `git pull origin feat/titan-capital-company`, `cd backend; .venv\Scripts\python.exe -m pytest -q`, start. |
| Optional keys | `scripts\set-secret.ps1 <name>`: `binance_testnet_key`/`_secret` (Binance Spot testnet), `alpha_vantage_key` (US daily bars), `fred_api_key`, `telegram_bot_token`/`telegram_chat_id`. Stored in Credential Manager, never in files. |
| Load test (offline) | `cd backend; .venv\Scripts\python.exe -m titan.loadtest --tasks 20000` |

## What runs each cycle (60 s)

quotes → venue heartbeat → reconcile unknown orders → resting orders → data quality → signals/forecasts →
mark & risk report → exits (stop/target/exit signal) → entries (backtest → 5 anonymous reviewers, risk /
statistics / data-quality vetoes → deterministic risk engine → paper broker) → governance. Research lab runs
daily on fresh daily bars and never routes to execution.

## Where to look

- Dashboard tabs: overview (equity, evidence), org (20 departments, registered vs active agents), markets,
  positions, strategies, research (6-market matrix, ranking), resources (tokens, workers), log, notifications,
  permissions.
- Every decision, order and notification is in the append-only SQLite tables in `backend\data\`.

## المشغّل المحلي

المشغّل المحلي (`backend\titan\ops\runner.py`) عامل دائم على جهاز المالك يلتقط أوامر `/titan` وينفّذها على فرع `titan/*` ويفتح PR مسودّة؛ لا يدمج أبدًا. يُشغَّل كمهمة مجدولة في ويندوز. أوامر التحكم (من مجلد `backend`):

| الأمر | الوظيفة |
|---|---|
| `python -m titan.ops.runner status` | يطبع حالة المشغّل (JSON): هل هو حي، الوضع، المهمة الحالية، الطابور. |
| `python -m titan.ops.runner pause` | إيقاف مؤقت: لا يستلم أوامر جديدة (ينشئ ملف `pause`). |
| `python -m titan.ops.runner resume` | استئناف: يحذف ملفي `pause` و`stop`. |
| `python -m titan.ops.runner stop` | إيقاف: ينشئ ملف `stop` فيتوقف المشغّل. يُستأنف بـ `resume`. |

الإزالة: `scripts\install-runner.ps1 -Uninstall` (تحذف المهمة المجدولة).

هذه الأوامر لا تمسّ وضع التداول (PAPER فقط) ولا حدود المخاطر ولا مفتاح الإيقاف الطارئ.
