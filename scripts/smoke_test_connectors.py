"""Live connector smoke test. Run on the owner's PC (the development sandbox
cannot reach these hosts). Read-only: public market data, plus SAHMK if a key
is stored. Places no orders, needs no Binance key.

    cd backend
    .\\.venv\\Scripts\\python ..\\scripts\\smoke_test_connectors.py

Prints a JSON summary and saves raw sample responses under
backend/tests/fixtures/captured/ so parsers can be checked against real data.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from titan.adapters.binance_market import BinancePublicData  # noqa: E402
from titan.adapters.saudi import SahmkDataAdapter  # noqa: E402
from titan.domain.models import Instrument, Market  # noqa: E402
from titan.net.http import UrllibClient  # noqa: E402
from titan.saudi.sahmk import SahmkReferenceData  # noqa: E402
from titan.security.secrets import SecretStore  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "backend" / "tests" / "fixtures" / "captured"


class RecordingHttp(UrllibClient):
    def get_json(self, base, path, params=None, headers=None):
        data = super().get_json(base, path, params, headers)
        OUT.mkdir(parents=True, exist_ok=True)
        name = path.strip("/").replace("/", "_") or "root"
        (OUT / f"{name}.json").write_text(json.dumps(data, indent=1)[:200_000], encoding="utf-8")
        return data


def check(name, fn, results):
    try:
        results[name] = {"ok": True, "detail": fn()}
    except Exception as e:  # report, never hide
        results[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}


def main() -> None:
    http = RecordingHttp()
    now = datetime.now(timezone.utc)
    r: dict = {"ran_at_utc": now.isoformat()}
    b = BinancePublicData(http)
    btc = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    check("binance_spot_time", lambda: b.server_time().isoformat(), r)
    check("binance_spot_quote", lambda: (lambda q: {"bid": str(q.bid), "ask": str(q.ask), "spread_bps": str(round(q.spread_bps, 2))})(b.get_quote(btc)), r)
    check("binance_spot_bars_1h_24", lambda: len(b.get_bars(btc, "1h", now - timedelta(hours=24), now)), r)
    check("binance_futures_funding", lambda: {k: str(v) for k, v in b.funding("BTCUSDT").items()}, r)
    check("binance_futures_oi", lambda: {k: str(v) for k, v in b.open_interest("BTCUSDT").items()}, r)
    try:
        s = SahmkDataAdapter(SecretStore(), http)
        if s.status().value == "ready":
            check("sahmk_last_price_2222", lambda: {"price": str(s.last_price("2222").price)}, r)
            # Saudi analysis module: capture raw reference-data samples so the
            # provisional parsers in titan/saudi/sahmk.py can be checked.
            # Starter+/Pro+ endpoints fail with 403 PLAN_LIMIT on lower plans; that is reported, not hidden.
            ref = SahmkReferenceData(SecretStore(), http)
            check("sahmk_market_summary_tasi", lambda: ref.market_summary("TASI"), r)
            check("sahmk_sectors", lambda: type(ref.sectors()).__name__, r)
            check("sahmk_company_2222", lambda: ref.company("2222").sector, r)
            check("sahmk_financials_2222", lambda: len(ref.financials("2222")), r)
            check("sahmk_dividends_2222", lambda: len(ref.dividends("2222")), r)
            check("sahmk_events_2222", lambda: len(ref.events("2222", limit=5)), r)
        else:
            r["sahmk"] = {"ok": False, "error": "no key stored (keyring service 'titan-ai', name 'sahmk_api_key')"}
    except Exception as e:
        r["sahmk"] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    print(json.dumps(r, indent=2))


if __name__ == "__main__":
    main()
