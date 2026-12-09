"""Five independent, anonymous reviewers for complex decisions.

- Each reviewer sees the same anonymized proposal (no proposer, no strategy
  name) and one lens. They run in parallel and do not see each other.
- Reviewer identities are drawn at random from the risk department's
  reviewer pool and stored only after the verdict is final.
- Decision: approve if at least 3 of 5 approve AND the risk lens approves
  (risk has a veto). The deterministic risk engine still runs afterwards;
  reviewers cannot loosen it.
"""
from __future__ import annotations

import random
from datetime import datetime, timezone

LENSES = ("risk", "statistics", "costs", "regime", "data_quality")


def review_lens(lens: str, proposal: dict) -> dict:
    p = proposal
    notes: list[str] = []
    ok = True
    if lens == "risk":
        if p.get("kill_switch"):
            ok = False; notes.append("kill switch engaged")
        stop_pct = (p["entry"] - p["stop"]) / p["entry"]
        if not (0.002 <= stop_pct <= 0.15):
            ok = False; notes.append(f"stop distance {stop_pct:.2%} outside 0.2%-15%")
        if p.get("open_positions", 0) >= p.get("max_open_positions", 5):
            ok = False; notes.append("max open positions reached")
        if p.get("side") != "buy":
            ok = False; notes.append("only long entries are allowed")
    elif lens == "statistics":
        oos = p.get("oos") or {}
        ins = p.get("ins") or {}
        if ins and ins.get("sharpe", 0) <= 0:
            ok = False; notes.append(f"in-sample Sharpe {ins.get('sharpe', 0):.2f} <= 0 (OOS result may be luck)")
        if oos.get("trades", 0) < 5:
            ok = False; notes.append(f"only {oos.get('trades', 0)} out-of-sample trades (<5)")
        if (oos.get("profit_factor") or 0) < 1.0:
            ok = False; notes.append(f"OOS profit factor {oos.get('profit_factor', 0):.2f} < 1")
        if oos.get("max_drawdown", 1) > 0.25:
            ok = False; notes.append("OOS drawdown > 25%")
    elif lens == "costs":
        rt = 2 * (p.get("fee_bps", 10) + p.get("slip_bps", 5)) / 1e4
        target = (p["take"] - p["entry"]) / p["entry"]
        if target < 4 * rt:
            ok = False; notes.append(f"target {target:.2%} < 4x round-trip cost {rt:.2%}")
    elif lens == "regime":
        fc = p.get("forecast") or {}
        if fc.get("vol_horizon") is None:
            ok = False; notes.append("no volatility forecast")
        elif fc["vol_horizon"] > 0.10:
            ok = False; notes.append(f"horizon volatility {fc['vol_horizon']:.1%} too high")
        if (fc.get("expected_move_pct") or 0) < -3:
            ok = False; notes.append("strong downward drift")
    elif lens == "data_quality":
        if p.get("quote_age_s", 999) > 10:
            ok = False; notes.append("quote older than 10 s")
        if p.get("spread_bps", 999) > 20:
            ok = False; notes.append(f"spread {p.get('spread_bps'):.1f} bps > 20")
        if not p.get("bars_ok", False):
            ok = False; notes.append(p.get("bars_issue") or "bar data failed quality check")
    else:
        raise ValueError(lens)
    return {"lens": lens, "approve": ok, "notes": notes or ["no objections"]}


def anonymize(proposal: dict) -> dict:
    hidden = {"proposer", "strategy_name", "agent"}
    return {k: v for k, v in proposal.items() if k not in hidden}


VETO_LENSES = ("risk", "statistics", "data_quality")


def decide(votes: list[dict]) -> dict:
    """>= 3 of 5 approvals AND no veto. Risk, statistics (evidence) and data quality are
    vetoes: a majority can never outvote missing evidence, bad data or a risk breach."""
    yes = sum(v["approve"] for v in votes)
    vetoes = [v["lens"] for v in votes if v["lens"] in VETO_LENSES and not v["approve"]]
    approved = yes >= 3 and not vetoes
    return {"approved": approved, "yes": yes, "no": len(votes) - yes, "risk_veto": "risk" in vetoes, "vetoes": vetoes,
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def run_board(workforce, proposal: dict, rng: random.Random | None = None) -> dict:
    rng = rng or random.Random()
    anon = anonymize(proposal)
    futures = [(lens, workforce.submit("review.lens", use_cache=False, lens=lens, proposal=anon)) for lens in LENSES]
    votes, agents = [], {}
    for lens, f in futures:
        r = f.result(timeout=30)
        if r.status != "ok":
            votes.append({"lens": lens, "approve": False, "notes": [f"reviewer error: {r.summary}"]})
        else:
            votes.append(r.data)
        agents[lens] = r.agent
    order = list(range(5))
    rng.shuffle(order)                      # slots A-E in random order: no lens/slot linkage
    slots = {chr(65 + i): votes[j] for i, j in enumerate(order)}
    verdict = decide(votes)
    verdict["slots"] = slots
    verdict["revealed_reviewers"] = agents  # revealed after the decision, for audit
    return verdict
