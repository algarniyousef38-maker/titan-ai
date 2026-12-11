"""Serve the dashboard against a fake-data runtime for browser tests (no network, paper only).
Usage: python tests/ui/serve_fake.py <port> <token_file> [--with-review]

--with-review records one five-reviewer board decision through the real review code
(titan.company.review.run_board) on a TEST proposal, so the 3D review hall can be exercised.
It is fixture data for browser tests only; the production runtime never does this."""
import os
import sys
import pathlib

os.environ["TITAN_FREE_DATA"] = "0"     # fixture has no network: never call the free Yahoo feed

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))
import tempfile  # noqa: E402

import uvicorn  # noqa: E402
from fakes import DictSecrets, FakeBinance, FakeStooq  # noqa: E402

from titan.api.server import create_app  # noqa: E402
from titan.company.runtime import CompanyRuntime  # noqa: E402

port, tok_file = int(sys.argv[1]), sys.argv[2]
rt = CompanyRuntime(tempfile.mkdtemp(), binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=3)
rt.cycle()
if "--with-review" in sys.argv:
    from titan.company.review import run_board
    proposal = {"symbol": "TEST/USDT", "side": "buy", "entry": 100.0, "stop": 97.0, "take": 109.0,
                "oos": {"trades": 3, "profit_factor": 1.4, "max_drawdown": 0.08}, "ins": {"sharpe": 0.6},
                "forecast": {"vol_horizon": 0.04, "expected_move_pct": 0.5}, "quote_age_s": 2, "spread_bps": 4,
                "bars_ok": True, "fee_bps": 10, "slip_bps": 5, "kill_switch": False, "open_positions": 0,
                "max_open_positions": 5, "proposer": "TEST", "strategy_name": "fixture"}
    verdict = run_board(rt.workforce, proposal)
    rt.store.decision("review_board", "TEST/USDT", "approved" if verdict["approved"] else "rejected",
                      {"proposal": {k: v for k, v in proposal.items() if k != "forecast"}, "verdict": verdict})
if "--with-markets" in sys.argv:
    # Fixture only: one multi-market research run on synthetic series, through the real lab code.
    import random as _r
    from titan.market.history import Series
    from titan.research import markets as MK

    from datetime import date, timedelta

    def _fake(market):
        days = [(date(2019, 1, 1) + timedelta(days=d)).isoformat() for d in range(1500)]
        out = []
        for k, s in enumerate(MK.UNIVERSES[market]["symbols"]):
            g, c = _r.Random(k + 1), [100.0]
            for _ in range(1499):
                c.append(c[-1] * (1 + g.gauss(0.0003, 0.012)))
            out.append(Series(s, "fixture", days, c, c))
        return out, {}
    rep = MK.run_all(loader=_fake)
    MK.record_run(rt.store, rep)
pathlib.Path(tok_file).write_text(rt.owner_token)
uvicorn.run(create_app(rt, start_loop=False), host="127.0.0.1", port=port, log_level="warning")
