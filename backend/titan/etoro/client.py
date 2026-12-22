"""Read-only client for eToro's official MCP server (https://mcp.public-api.etoro.com).

Safety, enforced here and covered by tests:
- only the tools in READ_TOOLS can be called. `place-trade`, `place-close`, `prepare-*` and
  `execute-write` are not in it and there is no method, flag or setting that adds them;
- `execute-read` accepts only the market-data and DEMO info routes in READ_PATHS, never a
  real-account route;
- the host is fixed; the key travels in the `x-user-key` header and is never logged or returned.

Official limits (route specs, 2026-12-22): market data 120 requests/60 s shared by all market-data
routes; demo eligibility and costs 20/60 s each. We stay at half of that.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal

from titan.adapters.base import Bar

MCP_URL = "https://mcp.public-api.etoro.com"
READ_TOOLS = frozenset({"get-tags", "get-all-routes", "get-route-spec", "get-my-profile-and-scopes",
                        "get-instruments-overview", "execute-read"})
_MD = r"/api/v[12]/market-data/"
READ_PATHS = tuple(re.compile(p) for p in (
    _MD + r"(exchanges|instrument-types|instruments|search|rates|stocks-industries)",
    _MD + r"instruments/(rates|search|history/closing-price)",
    r"/api/v1/market-data/instruments/\d+/history/candles/(asc|desc)/[A-Za-z]+/\d{1,4}",
    r"/api/v2/trading/info/demo/(costs|eligibility)",
))
CATALOG_TOOLS = frozenset({"get-tags", "get-all-routes", "get-route-spec"})      # work without a key
LIMITS = {"market": (60, 60.0), "costs": (10, 60.0), "eligibility": (10, 60.0), "catalog": (30, 60.0)}


class EtoroError(RuntimeError):
    """status: HTTP-like status from eToro (0 = no response). Message is safe to show."""

    def __init__(self, message: str, status: int = 0, code: str | None = None, retry_after: float | None = None):
        super().__init__(message)
        self.status, self.code, self.retry_after = status, code, retry_after


class EtoroAuthError(EtoroError):
    pass


class BlockedOperation(EtoroError):
    """Raised before any network traffic when something outside the read-only list is requested."""


class RateLimiter:
    def __init__(self, limits=None, clock=time.monotonic, sleep=time.sleep):
        self.limits, self.clock, self.sleep = dict(limits or LIMITS), clock, sleep
        self._hits: dict[str, deque] = {k: deque() for k in self.limits}
        self._lock = threading.Lock()

    def wait(self, group: str) -> None:
        n, window = self.limits[group]
        while True:
            with self._lock:
                now, q = self.clock(), self._hits[group]
                while q and now - q[0] >= window:
                    q.popleft()
                if len(q) < n:
                    q.append(now)
                    return
                delay = window - (now - q[0])
            self.sleep(max(delay, 0.01))


def _http(body: bytes, headers: dict) -> tuple[int, str]:
    req = urllib.request.Request(MCP_URL, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as r:  # noqa: S310 (fixed official host)
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise EtoroError(f"network: {type(e).__name__}") from None


def _rpc_payload(raw: str) -> dict:
    """The server answers either plain JSON or one server-sent event line."""
    for line in raw.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:])
    return json.loads(raw)


class EtoroClient:
    def __init__(self, user_key: str | None = None, api_key: str | None = None, proxy_auth: bool = False,
                 http=None, limiter: RateLimiter | None = None):
        # proxy_auth: a trusted egress proxy adds x-user-key (cloud sessions); we never see the value.
        self._user_key, self._api_key = user_key, api_key
        self.configured = bool(user_key) or proxy_auth
        self._http = http or _http
        self.limiter = limiter or RateLimiter()
        self.calls = 0
        self.last_ok: datetime | None = None
        self.last_error: str | None = None

    def __repr__(self) -> str:
        return "EtoroClient(<redacted>)"

    # ------------------------------------------------------------ transport
    def call(self, tool: str, args: dict | None = None):
        args = args or {}
        if tool not in READ_TOOLS:
            raise BlockedOperation(f"tool '{tool}' is blocked: this integration is read-only")
        group = "catalog" if tool in CATALOG_TOOLS else "market"
        if tool == "execute-read":
            path = str(args.get("path", ""))
            if not any(p.fullmatch(path) for p in READ_PATHS):
                raise BlockedOperation(f"path '{path[:120]}' is blocked: market data and demo info only")
            group = "costs" if path.endswith("/costs") else "eligibility" if path.endswith("/eligibility") else group
        if tool not in CATALOG_TOOLS and not self.configured:
            raise EtoroAuthError("etoro_user_key is not configured", 401, "NotConfigured")
        try:
            out = self._call(tool, args, group)
        except EtoroError as e:
            self.last_error = str(e)
            raise
        self.last_ok, self.last_error = datetime.now(timezone.utc), None
        return out

    def _call(self, tool: str, args: dict, group: str):
        self.limiter.wait(group)
        # The endpoint's CDN refuses Python's default agent string; identify as a plain MCP client.
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "User-Agent": "mcp-http-client/1.0"}
        if self._user_key:
            headers["x-user-key"] = self._user_key
        if self._api_key:
            headers["x-api-key"] = self._api_key
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": tool, "arguments": args}}).encode()
        self.calls += 1
        status, raw = self._http(body, headers)
        if status == 401:
            raise EtoroAuthError("eToro refused the connection credentials", 401, "Unauthorized")
        if status != 200:
            raise EtoroError(f"MCP HTTP {status}", status)
        try:
            rpc = _rpc_payload(raw)
            if "error" in rpc:
                raise EtoroError(f"MCP error {rpc['error'].get('code')}")
            text = rpc["result"]["content"][0]["text"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise EtoroError("unexpected MCP response shape", status) from None
        try:
            data = json.loads(text)
        except ValueError:
            if tool == "get-route-spec":
                return text
            raise EtoroError("MCP tool returned non-JSON text", status) from None
        if isinstance(data, dict) and isinstance(data.get("statusCode"), int):
            self._raise_upstream(data)
        return data

    @staticmethod
    def _raise_upstream(d: dict) -> None:
        st = d["statusCode"]
        # 206 = partial result: fine, missing instruments are simply absent.
        if 200 <= st < 300 and not (d.get("error") and d.get("body") is None and "body" in d):
            return
        blob = f"{d.get('body') or ''} {d.get('error') or ''}"
        m = re.search(r'errorCode\\?"\s*:\s*\\?"([A-Za-z]+)', blob)
        code = m.group(1) if m else None
        if st in (401, 403) or code in ("InvalidKey", "Unauthorized"):
            raise EtoroAuthError(f"eToro rejected the key ({code or st})", st, code)
        raise EtoroError(f"eToro HTTP {st}" + (f" ({code})" if code else ""), st, code, d.get("retryAfterSeconds"))

    def read(self, path: str, query: dict | None = None, body: dict | None = None):
        args: dict = {"path": path}
        if query:
            args["query"] = {k: str(v) for k, v in query.items()}
        if body is not None:
            args["body"] = json.dumps(body)
        d = self.call("execute-read", args)
        if d.get("bodyTruncated"):
            raise EtoroError("eToro response was truncated", d.get("statusCode", 0))
        try:
            return json.loads(d["body"])
        except (KeyError, TypeError, ValueError):
            raise EtoroError("eToro response body is not JSON", d.get("statusCode", 0)) from None

    # ------------------------------------------------------------ operations
    def catalog(self) -> dict:
        t = self.call("get-tags")
        return {"api_version": t.get("apiVersion"), "skill_version": t.get("skillVersion"),
                "routes": t.get("totalRouteCount"), "groups": t.get("tags") or {}}

    def scopes(self) -> list[str]:
        """Granted scopes only. The profile also carries name and birth date: dropped here."""
        d = self.call("get-my-profile-and-scopes")
        return sorted((d.get("profile") or {}).get("scopes") or [])

    def instrument_types(self) -> dict[int, str]:
        d = self.read("/api/v1/market-data/instrument-types")
        return {int(x["instrumentTypeID"]): x["instrumentTypeDescription"] for x in d.get("instrumentTypes") or []}

    def instruments(self, page_size: int = 500, max_pages: int = 60) -> tuple[list[dict], bool]:
        """Every instrument eToro lists, and whether the listing is complete."""
        fields = ("instrumentId,internalSymbolFull,displayname,internalAssetClassId,internalAssetClassName,internalExchangeName,"
                  "isDelisted,isCurrentlyTradable,isBuyEnabled,isHiddenFromClient")
        out: dict[int, dict] = {}
        total = None
        for page in range(1, max_pages + 1):
            d = self.read("/api/v1/market-data/search", {"fields": fields, "pageSize": page_size, "pageNumber": page})
            items = d.get("items") or []
            total = d.get("totalItems", total)
            before = len(out)
            out.update({int(x["instrumentId"]): x for x in items if x.get("instrumentId") is not None})
            if not items or len(out) == before or (total is not None and len(out) >= total):
                break
        return list(out.values()), total is not None and len(out) >= total

    def rates(self, ids: list[int]) -> dict[int, dict]:
        d = self.read("/api/v2/market-data/rates", {"instrumentIds": ",".join(str(int(i)) for i in ids)})
        return {int(r["instrumentId"]): r for r in d.get("results") or [] if r.get("bid") and r.get("ask")}

    def daily_bars(self, instrument_id: int, count: int = 1000) -> list[Bar]:
        """Oldest first."""
        d = self.read(f"/api/v1/market-data/instruments/{int(instrument_id)}/history/candles/desc/OneDay/{min(count, 1000)}")
        bars = {}
        for grp in d.get("candles") or []:
            for c in grp.get("candles") or []:
                v = [Decimal(str(c[k])) for k in ("open", "high", "low", "close")]
                if min(v) > 0:
                    ts = datetime.fromisoformat(c["fromDate"].replace("Z", "+00:00"))
                    ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
                    bars[ts] = Bar(ts, *v, Decimal(str(c.get("volume") or 0)), "etoro")
        return [bars[t] for t in sorted(bars)]

    def eligibility(self, symbols: list[str]) -> dict:
        return self.read("/api/v2/trading/info/demo/eligibility", body={"symbols": symbols[:100]})

    def demo_costs(self, symbol: str, amount_usd: float) -> list[dict]:
        """What-if cost of a 1x long on the DEMO account. Nothing is ordered."""
        d = self.read("/api/v2/trading/info/demo/costs", body={
            "action": "open", "transaction": "buy", "symbol": symbol, "orderType": "mkt", "leverage": 1,
            "amount": amount_usd, "orderCurrency": "usd"})
        return d.get("costs") or []
