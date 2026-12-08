"""Start TITAN CAPITAL AI:  python -m titan  [--port 8766] [--every 60]"""
from __future__ import annotations

import argparse
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="titan")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--every", type=int, default=60, help="seconds between company cycles")
    ap.add_argument("--data", default="data")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rotate-token", action="store_true",
                    help="issue a new owner token, print it once, and exit (restart TITAN afterwards)")
    a = ap.parse_args(argv)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        print("Refusing to bind outside loopback. Use Tailscale serve for phone access.", file=sys.stderr)
        return 2
    import uvicorn

    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    try:
        from titan.security.secrets import SecretStore
        secrets = SecretStore()
    except Exception:  # noqa: BLE001
        secrets = None
    rt = CompanyRuntime(a.data, bind_host=a.host, secret_store=secrets, max_workers=a.workers)
    if a.rotate_token:
        print(f"New owner token: {rt.rotate_owner_token()}")
        print("The old token no longer works. Restart TITAN (scripts\\start.ps1).")
        return 0
    print("=" * 60)
    print(" TITAN CAPITAL AI  -  PAPER MODE (live trading disabled)")
    print(f" Command center: http://{a.host}:{a.port}/")
    print(f" Owner token:    {rt.owner_token}")
    print(f" Agents registered: {rt.workforce.stats()['registered']:,}")
    print("=" * 60, flush=True)
    uvicorn.run(create_app(rt, every_s=a.every), host=a.host, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
