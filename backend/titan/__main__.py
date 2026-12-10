"""Start TITAN CAPITAL AI:  python -m titan  [--port 8766] [--every 60]

Cloud:  python -m titan --cloud   (binds 0.0.0.0:$PORT; see docs/CLOUD.md)
In cloud mode the owner token and every key come from TITAN_SECRET_* env vars,
TITAN_ALLOWED_HOSTS must name the public hostname, and the token is never printed.
Trading stays PAPER: nothing here can enable live trading.
"""
from __future__ import annotations

import argparse
import os
import sys

MIN_TOKEN_LEN = 32


def trusted_proxies(env) -> list[str]:
    """IPs/CIDRs of reverse proxies allowed to set X-Forwarded-For (TITAN_TRUSTED_PROXIES).
    Empty (default) = forwarded headers are ignored and the socket peer is the client.
    Wildcards and catch-all networks are refused: they would let any client spoof its IP
    and dodge the per-IP login lockout."""
    import ipaddress
    out = []
    for raw in env.get("TITAN_TRUSTED_PROXIES", "").split(","):
        h = raw.strip()
        if not h:
            continue
        if h == "*":
            raise ValueError("TITAN_TRUSTED_PROXIES must not be '*'")
        try:
            net = ipaddress.ip_network(h, strict=False)
        except ValueError:
            raise ValueError(f"TITAN_TRUSTED_PROXIES entry is not an IP or CIDR: {h!r}") from None
        if net.prefixlen < (8 if net.version == 4 else 32):
            raise ValueError(f"TITAN_TRUSTED_PROXIES network too broad: {h}")
        out.append(h)
    return out


def cloud_preflight(env) -> str | None:
    """Reasons cloud mode must not start, or None. Kept pure for tests."""
    hosts = [h.strip() for h in env.get("TITAN_ALLOWED_HOSTS", "").split(",") if h.strip()]
    if not hosts:
        return "TITAN_ALLOWED_HOSTS must list the public hostname (e.g. titan-xyz.onrender.com)"
    if any(h in ("*", "0.0.0.0") for h in hosts):
        return "wildcard hosts are not allowed"
    tok = env.get("TITAN_SECRET_OWNER_TOKEN", "")
    if len(tok) < MIN_TOKEN_LEN:
        return f"TITAN_SECRET_OWNER_TOKEN must be set (>= {MIN_TOKEN_LEN} random characters)"
    try:
        trusted_proxies(env)
    except ValueError as e:
        return str(e)
    if env.get("TITAN_LIVE_TRADING") not in (None, "", "0", "false", "False"):
        return "live trading cannot be enabled by configuration (paper only until the owner approves on his PC)"
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(prog="titan")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--cloud", action="store_true", default=os.environ.get("TITAN_CLOUD") == "1",
                    help="cloud deployment: bind 0.0.0.0:$PORT, secrets from TITAN_SECRET_* env vars")
    ap.add_argument("--every", type=int, default=60, help="seconds between company cycles")
    ap.add_argument("--data", default="data")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rotate-token", action="store_true",
                    help="issue a new owner token, print it once, and exit (restart TITAN afterwards)")
    a = ap.parse_args(argv)
    if a.cloud:
        problem = cloud_preflight(os.environ)
        if problem:
            print(f"Cloud mode refused: {problem}", file=sys.stderr)
            return 2
        if a.rotate_token:
            print("Rotate TITAN_SECRET_OWNER_TOKEN in the hosting provider's secret settings.", file=sys.stderr)
            return 2
        a.host = a.host or "0.0.0.0"   # noqa: S104 - container; Host/Origin allow-list + owner token guard it
        a.port = a.port or int(os.environ.get("PORT", "8766"))
    else:
        a.host = a.host or "127.0.0.1"
        a.port = a.port or 8766
        if a.host not in ("127.0.0.1", "localhost", "::1"):
            print("Refusing to bind outside loopback. Use --cloud (docs/CLOUD.md) or Tailscale serve.", file=sys.stderr)
            return 2
    import uvicorn

    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    try:
        from titan.security.secrets import EnvBackend, SecretStore
        secrets = SecretStore(EnvBackend()) if a.cloud else SecretStore()
    except Exception:  # noqa: BLE001
        secrets = None
    rt = CompanyRuntime(a.data, bind_host=a.host, secret_store=secrets, max_workers=a.workers, cloud=a.cloud)
    if a.rotate_token:
        print(f"New owner token: {rt.rotate_owner_token()}")
        print("The old token no longer works. Restart TITAN (scripts\\start.ps1).")
        return 0
    print("=" * 60)
    print(" TITAN CAPITAL AI  -  PAPER MODE (live trading disabled)")
    if a.cloud:
        print(f" Cloud mode: listening on {a.host}:{a.port}; hosts: {os.environ['TITAN_ALLOWED_HOSTS']}")
        print(" Owner token:    (from TITAN_SECRET_OWNER_TOKEN; not printed)")
    else:
        print(f" Command center: http://{a.host}:{a.port}/")
        print(f" Owner token:    {rt.owner_token}")
    print(f" Agents registered: {rt.workforce.stats()['registered']:,}")
    print("=" * 60, flush=True)
    proxies = trusted_proxies(os.environ) if a.cloud else []
    # Forwarded headers are handled inside the app (only from TITAN_TRUSTED_PROXIES), never by uvicorn.
    uvicorn.run(create_app(rt, every_s=a.every, cloud=a.cloud, trusted_proxies=proxies), host=a.host, port=a.port,
                log_level="warning", proxy_headers=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
