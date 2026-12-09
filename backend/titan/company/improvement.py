"""Versioned strategy registry with promotion and automatic rollback.

The improvement department may only change STRATEGY parameters listed in
MUTABLE_PARAMS. Risk limits, permissions and safety settings live in
titan.config / titan.company.departments and are outside its reach: any
attempt to pass other keys raises ProtectedSetting.
"""
from __future__ import annotations

import json
import random
from dataclasses import asdict, fields, replace

from titan.research.quant import TrendParams, walk_forward
from titan.store.db import Store, iso

MUTABLE_PARAMS = {f.name for f in fields(TrendParams)}
STRATEGY = "trend_rsi"


# Automatic champion promotion is DISABLED (review #10 P0-5): ~10 days of 15m
# data and a reused OOS window cannot establish generalization. Candidates are
# recorded as research results only. Enabling this is a code change + review.
AUTO_PROMOTION_ENABLED = False


class ProtectedSetting(PermissionError):
    pass


def guard(changes: dict) -> None:
    bad = set(changes) - MUTABLE_PARAMS
    if bad:
        raise ProtectedSetting(f"improvement may not change: {sorted(bad)}")


def promotion_ok(cand: dict, base: dict) -> bool:
    """A candidate must be good on BOTH segments, not just lucky out of sample:
    positive in-sample and out-of-sample Sharpe, beat the champion OOS by a
    margin, not lose to it in-sample, keep drawdown in check and trade enough."""
    return (cand["is_sharpe"] > 0 and cand["oos_sharpe"] > 0
            and cand["is_sharpe"] >= base["is_sharpe"] - 0.25
            and cand["oos_sharpe"] > base["oos_sharpe"] + 0.1
            and cand["oos_max_dd"] <= max(base["oos_max_dd"], 0.01) * 1.1
            and cand["oos_trades"] >= 8 and cand["oos_pf"] > 1.0)


class StrategyRegistry:
    def __init__(self, store: Store):
        self.s = store
        if not self.s.one("SELECT COUNT(*) FROM strategies WHERE name=?", (STRATEGY,)):
            self._insert(TrendParams(), "champion", {}, None, "initial default version")
        self._revalidate_champion()

    def _revalidate_champion(self) -> None:
        """Champions promoted under an older, weaker rule are rolled back if
        their recorded metrics fail today's rule (negative in-sample Sharpe)."""
        cid, _, m = self.champion()
        row = self.s.one("SELECT parent, note FROM strategies WHERE id=?", (cid,))
        # only versions that were PROMOTED are revalidated; a rollback result is a
        # baseline and is never rolled back again (prevents a loop per restart)
        if row is None or row["parent"] is None or not (row["note"] or "").startswith("promoted") \
                or not m or m.get("is_sharpe", 1) > 0:
            return
        parent = row["parent"]
        prow = self.s.one("SELECT params FROM strategies WHERE id=?", (parent,))
        self.s.exec("UPDATE strategies SET status='rolled_back' WHERE id=?", (cid,))
        nid = self._insert(TrendParams(**json.loads(prow)), "champion", {}, cid,
                           "rollback: promoted under old rule with negative in-sample Sharpe")
        self.s.decision("strategy_rollback", STRATEGY, "rolled_back", {"from": cid, "to": nid, "reason": "revalidation"})

    def _insert(self, p: TrendParams, status: str, metrics: dict, parent, note: str) -> int:
        v = (self.s.one("SELECT MAX(version) FROM strategies WHERE name=?", (STRATEGY,)) or 0) + 1
        cur = self.s.exec("INSERT INTO strategies(ts,name,version,params,status,metrics,parent,note) VALUES(?,?,?,?,?,?,?,?)",
                          (iso(), STRATEGY, v, json.dumps(asdict(p)), status, json.dumps(metrics), parent, note))
        return cur.lastrowid

    def champion(self) -> tuple[int, TrendParams, dict]:
        r = self.s.one("SELECT id, params, metrics FROM strategies WHERE name=? AND status='champion' "
                       "ORDER BY id DESC LIMIT 1", (STRATEGY,))
        return r["id"], TrendParams(**json.loads(r["params"])), json.loads(r["metrics"] or "{}")

    def history(self) -> list[dict]:
        rows = self.s.q("SELECT * FROM strategies WHERE name=? ORDER BY id DESC LIMIT 50", (STRATEGY,))
        for r in rows:
            r["params"] = json.loads(r["params"]); r["metrics"] = json.loads(r["metrics"] or "{}")
        return rows

    def set_metrics(self, sid: int, metrics: dict) -> None:
        # strategies rows are updatable only for metrics/status (versions are immutable params)
        self.s.exec("UPDATE strategies SET metrics=? WHERE id=?", (json.dumps(metrics), sid))

    # ------------------------------------------------------------ mutate
    @staticmethod
    def mutate(p: TrendParams, rng: random.Random, n: int = 6) -> list[TrendParams]:
        out = []
        tries = 0
        while len(out) < n and tries < 200:
            tries += 1
            changes = {}
            for name in rng.sample(sorted(MUTABLE_PARAMS), 2):
                v = getattr(p, name)
                if isinstance(v, int):
                    changes[name] = max(2, v + rng.choice([-10, -5, -2, 2, 5, 10]))
                else:
                    changes[name] = round(v * rng.choice([0.8, 0.9, 1.1, 1.25]), 2)
            guard(changes)
            c = replace(p, **changes)
            if c.valid() and c != p and c not in out:
                out.append(c)
        return out

    # ----------------------------------------------------------- evaluate
    def evaluate_and_maybe_promote(self, bars: dict[str, tuple], rng: random.Random) -> dict:
        """bars: symbol -> (o,h,l,c). Candidates are chosen on IN-SAMPLE only;
        promotion needs a better OUT-OF-SAMPLE result on every symbol average."""
        cid, champ, _ = self.champion()

        def score(p):
            res = {sym: walk_forward(p, *ohlc) for sym, ohlc in bars.items()}
            ins = sum(r["in_sample"]["sharpe"] for r in res.values()) / len(res)
            oos = sum(r["out_of_sample"]["sharpe"] for r in res.values()) / len(res)
            dd = max(r["out_of_sample"]["max_drawdown"] for r in res.values())
            tr = sum(r["out_of_sample"]["trades"] for r in res.values())
            pf = [r["out_of_sample"]["profit_factor"] for r in res.values()]
            pf = sum(min(x, 5) for x in pf) / len(pf)
            return {"is_sharpe": ins, "oos_sharpe": oos, "oos_max_dd": dd, "oos_trades": tr, "oos_pf": pf,
                    "per_symbol": res}

        base = score(champ)
        self.set_metrics(cid, {k: v for k, v in base.items() if k != "per_symbol"})
        cands = self.mutate(champ, rng)
        scored = sorted(((score(c), c) for c in cands), key=lambda t: t[0]["is_sharpe"], reverse=True)
        if not scored:
            return {"action": "none", "reason": "no valid variants"}
        best_s, best = scored[0]                 # picked on in-sample only
        m = {k: v for k, v in best_s.items() if k != "per_symbol"}
        trials = (self.s.get("improvement_trials", 0) or 0) + len(scored)
        self.s.put("improvement_trials", trials)
        m["trial_count_total"] = trials
        better = promotion_ok(best_s, base)
        if better and AUTO_PROMOTION_ENABLED:
            self.s.exec("UPDATE strategies SET status='retired' WHERE id=?", (cid,))
            nid = self._insert(best, "champion", m, cid, "promoted: better out-of-sample Sharpe")
            self.s.decision("strategy_promotion", STRATEGY, "promoted", {"from": cid, "to": nid, "metrics": m})
            return {"action": "promoted", "id": nid, "metrics": m, "baseline": {k: v for k, v in base.items() if k != "per_symbol"}}
        status, note = ("research", "passes rule; auto-promotion disabled (research only)") if better else \
            ("rejected", "candidate did not pass the promotion rule")
        self._insert(best, status, m, cid, note)
        return {"action": "kept_champion", "candidate_status": status, "candidate": m, "baseline": {k: v for k, v in base.items() if k != "per_symbol"}}

    def rollback_if_failing(self, live_trades: list, min_trades: int = 8) -> dict:
        """Auto-rollback: if the current champion is a PROMOTED version and its
        own last `min_trades` paper trades lost money net of fees, restore its
        parent. A version restored by rollback is never rolled back again
        (no oscillation). Trades are attributed by strategy version id."""
        cid, _, _ = self.champion()
        row = self.s.one("SELECT parent, note FROM strategies WHERE id=?", (cid,))
        if row is None or row["parent"] is None or not (row["note"] or "").startswith("promoted"):
            return {"action": "none"}
        parent = row["parent"]
        mine = [t["pnl"] if isinstance(t, dict) else t for t in live_trades
                if not isinstance(t, dict) or t.get("sid") == cid]
        if len(mine) < min_trades:
            return {"action": "none"}
        recent = mine[-min_trades:]
        if sum(recent) >= 0:
            return {"action": "none"}
        prow = self.s.one("SELECT params FROM strategies WHERE id=?", (parent,))
        self.s.exec("UPDATE strategies SET status='rolled_back' WHERE id=?", (cid,))
        nid = self._insert(TrendParams(**json.loads(prow)), "champion", {}, cid, f"auto-rollback to v-id {parent}")
        self.s.decision("strategy_rollback", STRATEGY, "rolled_back", {"from": cid, "to": nid, "recent_pnl": sum(recent)})
        return {"action": "rolled_back", "id": nid}
