"""Start TITAN CAPITAL AI:  python -m titan  [--port 8765] [--every 60]"""
from __future__ import annotations

import argparse
import sys


def main(argv=None):
    ap = argparse.ArgumentParser(prog="titan")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--every", type=int, default=60, help="seconds between company cycles")
    ap.add_argument("--data", default="data")
    ap.add_argument("--workers", type=int, default=8)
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
