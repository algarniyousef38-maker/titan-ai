"""Deterministic pre-trade risk engine.

Rules:
- Pure, deterministic code. No model calls, no network, no randomness.
- Every order goes through `evaluate`. The execution layer refuses any
  order that does not carry an approval produced here.
- No AI agent can override a rejection: there is no override parameter.
- All checks run; the decision lists every failed rule code so the owner
  sees the full picture, not just the first failure.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from titan.config import IBKR_OPTIONS_MAX_SAR, AccountRiskConfig, SystemRiskConfig
from titan.domain.models import (
    Environment,
    Intent,
    Market,
    OrderRequest,
    OrderType,
    Position,
    Quote,
    RiskDecision,
    Side,
)
from titan.risk.state import AccountState, RiskState
from titan.scheduling.sessions import SessionCalendar

BPS = Decimal("10000")


class RiskEngine:
    def __init__(self, config: SystemRiskConfig, state: RiskState, calendar: SessionCalendar):
        self.config = config
        self.state = state
        self.calendar = calendar

    # ------------------------------------------------------------------ api
    def evaluate(self, order: OrderRequest, quote: Quote | None, now: datetime) -> RiskDecision:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        d = RiskDecision(approved=True)
        acct = self.config.account(order.account_id)
        if acct is None:
            d.reject("UNKNOWN_ACCOUNT")
            return d
        st = self.state.accounts.get(order.account_id)
        if st is None:
            d.reject("NO_ACCOUNT_STATE")
            return d

        self._check_kill_switch(order, d)
        self._check_environment(order, acct, d)
        self._check_market_enabled(order, acct, d)
        self._check_connectivity(acct, st, now, d)
        self._check_basic_fields(order, d)
        self._check_leverage_and_short(order, acct, st, d)

        if order.intent == Intent.REDUCE:
            # Exits must stay possible: no session, quote, slippage, duplicate-window,
            # loss-limit or kill-switch gates. Only identity and position bounds.
            self._check_client_id(order, d)
            self._check_reduce(order, st, d)
        else:
            self._check_session(order, now, d)
            self._check_reconciliation(acct, st, now, d)
            self._check_client_id(order, d)
            self._check_duplicate_window(order, acct, now, d)
            price = self._check_quote(order, acct, quote, now, d)
            if price is not None:
                self._check_slippage(order, acct, quote, d)  # type: ignore[arg-type]
                fx = self._fx(order.instrument.currency, d)
                if fx is not None:
                    self._check_exposure(order, acct, st, price, fx, d)
            self._check_loss_limits(order, acct, st, now, d)
            self._check_averaging_down(order, st, d)

        if d.approved:
            self._record(order, st, now)
        return d

    def order_terminal(self, account_id: str, client_order_id: str) -> None:
        """Called by the gateway when an order is filled, cancelled or rejected."""
        st = self.state.accounts.get(account_id)
        if st is not None:
            st.working.pop(client_order_id, None)

    def monitor(self, now: datetime) -> list[str]:
        """Independent of order flow: engage the kill switch on loss breaches.
        Run on a timer (Phase 8 scheduler)."""
        breaches = []
        for a in self.config.accounts:
            st = self.state.accounts.get(a.account_id)
            if st is None or st.peak_equity_sar <= 0:
                continue
            dd = (st.peak_equity_sar - st.current_equity_sar) / st.peak_equity_sar
            if dd >= a.max_drawdown_pct:
                self.state.engage_kill_switch(f"max drawdown breached on {a.account_id}")
                breaches.append(a.account_id)
        return breaches

    # --------------------------------------------------------------- checks
    def _check_kill_switch(self, o: OrderRequest, d: RiskDecision) -> None:
        if self.state.kill_switch and o.intent == Intent.OPEN:
            d.reject("KILL_SWITCH_ENGAGED")
        else:
            d.checks_passed.append("kill_switch")

    def _check_environment(self, o: OrderRequest, a: AccountRiskConfig, d: RiskDecision) -> None:
        if o.environment == Environment.LIVE:
            if not self.config.live_trading_enabled:
                d.reject("LIVE_TRADING_DISABLED")
                return
            if not a.live_enabled:
                d.reject("ACCOUNT_LIVE_DISABLED")
                return
        d.checks_passed.append("environment")

    def _check_market_enabled(self, o: OrderRequest, a: AccountRiskConfig, d: RiskDecision) -> None:
        if o.instrument.market not in a.markets:
            d.reject("MARKET_NOT_ENABLED_FOR_ACCOUNT")
        else:
            d.checks_passed.append("market_enabled")

    def _check_session(self, o: OrderRequest, now: datetime, d: RiskDecision) -> None:
        # Reducing exposure is allowed outside sessions (the broker may still
        # reject it); opening new exposure is not.
        if o.intent == Intent.OPEN and not self.calendar.is_open_for_new_positions(o.instrument.market, now):
            d.reject("OUTSIDE_SESSION")
        else:
            d.checks_passed.append("session")

    def _check_connectivity(self, a: AccountRiskConfig, st: AccountState, now: datetime, d: RiskDecision) -> None:
        if st.last_heartbeat is None or now - st.last_heartbeat > timedelta(seconds=a.max_heartbeat_age_s):
            d.reject("BROKER_HEARTBEAT_STALE")
        else:
            d.checks_passed.append("connectivity")

    def _check_reconciliation(self, a: AccountRiskConfig, st: AccountState, now: datetime, d: RiskDecision) -> None:
        if (
            not st.reconciliation_ok
            or st.last_reconciled_at is None
            or now - st.last_reconciled_at > timedelta(seconds=a.max_reconciliation_age_s)
        ):
            d.reject("RECONCILIATION_NOT_CURRENT")
        else:
            d.checks_passed.append("reconciliation")

    def _fingerprint(self, o: OrderRequest) -> str:
        i = o.instrument
        return "|".join(str(x) for x in (o.account_id, i.symbol, i.market.value, i.expiry, i.strike,
                                          i.option_right, o.side.value, o.intent.value, o.quantity))

    def _check_client_id(self, o: OrderRequest, d: RiskDecision) -> None:
        if o.client_order_id in self.state.seen_client_ids:
            d.reject("DUPLICATE_CLIENT_ORDER_ID")
        else:
            d.checks_passed.append("client_id")

    def _check_duplicate_window(self, o: OrderRequest, a: AccountRiskConfig, now: datetime, d: RiskDecision) -> None:
        fp = self._fingerprint(o)
        window = timedelta(seconds=a.duplicate_window_s)
        for f, ts in self.state.recent_fingerprints:
            if f == fp and now - ts < window:
                d.reject("DUPLICATE_ORDER_WITHIN_WINDOW")
                return
        d.checks_passed.append("duplicate_window")

    def _check_basic_fields(self, o: OrderRequest, d: RiskDecision) -> None:
        ok = True
        if o.quantity <= 0:
            d.reject("NON_POSITIVE_QUANTITY"); ok = False
        if o.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and (o.limit_price is None or o.limit_price <= 0):
            d.reject("LIMIT_PRICE_REQUIRED"); ok = False
        if o.order_type in (OrderType.STOP, OrderType.STOP_LIMIT) and (o.stop_price is None or o.stop_price <= 0):
            d.reject("STOP_PRICE_REQUIRED"); ok = False
        if o.instrument.market == Market.US_OPTIONS and o.order_type != OrderType.LIMIT:
            d.reject("OPTIONS_REQUIRE_LIMIT_ORDERS"); ok = False
        if ok:
            d.checks_passed.append("fields")

    def _check_quote(self, o: OrderRequest, a: AccountRiskConfig, q: Quote | None, now: datetime,
                     d: RiskDecision) -> Decimal | None:
        if q is None:
            d.reject("NO_QUOTE"); return None
        if q.instrument.symbol != o.instrument.symbol or q.instrument.market != o.instrument.market:
            d.reject("QUOTE_INSTRUMENT_MISMATCH"); return None
        if q.is_delayed:
            d.reject("QUOTE_DELAYED"); return None
        if now - q.ts > timedelta(seconds=a.max_quote_age_s):
            d.reject("QUOTE_STALE"); return None
        if q.bid <= 0 or q.ask <= 0 or q.ask < q.bid:
            d.reject("QUOTE_INVALID"); return None
        if q.spread_bps > a.max_spread_bps:
            d.reject("SPREAD_TOO_WIDE"); return None
        d.checks_passed.append("quote_liquidity")
        # Price used for exposure: worst plausible fill.
        if o.order_type == OrderType.LIMIT and o.limit_price is not None:
            return o.limit_price
        return q.ask if o.side == Side.BUY else q.bid

    def _check_slippage(self, o: OrderRequest, a: AccountRiskConfig, q: Quote, d: RiskDecision) -> None:
        mid = q.mid
        if o.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and o.limit_price is not None:
            px = o.limit_price
        else:
            px = q.ask if o.side == Side.BUY else q.bid
        adverse = (px - mid) if o.side == Side.BUY else (mid - px)
        if adverse / mid * BPS > a.max_slippage_bps:
            d.reject("SLIPPAGE_LIMIT")
        else:
            d.checks_passed.append("slippage")

    def _fx(self, ccy: str, d: RiskDecision) -> Decimal | None:
        r = self.config.fx_to_sar.get(ccy)
        if r is None or r <= 0:
            d.reject("FX_RATE_MISSING")
            return None
        return r

    @staticmethod
    def _position_for(st: AccountState, o: OrderRequest) -> Position | None:
        if st.snapshot is None:
            return None
        for p in st.snapshot.positions:
            if p.instrument == o.instrument:
                return p
        return None

    def _check_exposure(self, o: OrderRequest, a: AccountRiskConfig, st: AccountState, price: Decimal,
                        fx: Decimal, d: RiskDecision) -> None:
        i = o.instrument
        notional_sar = price * o.quantity * i.multiplier * fx
        pos = self._position_for(st, o)
        # Percent limits apply to what the account actually has: never more than the
        # allocation, and less once equity has fallen below it. Never larger.
        base = self.risk_base_sar(a, st)

        # --- OPEN orders ---
        if i.market == Market.US_OPTIONS:
            if o.side == Side.SELL:
                d.reject("SHORT_OPTIONS_NOT_ALLOWED"); return  # undefined/large risk vs 100 SAR cap
            cap = min(base, IBKR_OPTIONS_MAX_SAR)
            existing = self._options_premium_sar(st, d)
            if existing is None:
                return
            if existing + notional_sar > cap:
                d.reject("OPTIONS_ALLOCATION_CAP"); return
        else:
            if o.protective_stop is None:
                d.reject("PROTECTIVE_STOP_REQUIRED"); return
            if o.side == Side.BUY and o.protective_stop >= price:
                d.reject("PROTECTIVE_STOP_WRONG_SIDE"); return
            if o.side == Side.SELL and o.protective_stop <= price:
                d.reject("PROTECTIVE_STOP_WRONG_SIDE"); return
            loss_to_stop_sar = abs(price - o.protective_stop) * o.quantity * i.multiplier * fx
            if loss_to_stop_sar > a.risk_per_trade_pct * base:
                d.reject("RISK_PER_TRADE_LIMIT"); return

        existing_pos_sar = Decimal("0")
        if pos is not None:
            existing_pos_sar = abs(pos.quantity) * pos.mark_price * i.multiplier * fx
        if existing_pos_sar + notional_sar > a.max_position_pct * base and i.market != Market.US_OPTIONS:
            d.reject("MAX_POSITION_EXPOSURE"); return

        gross_sar = self._gross_exposure_sar(st) + self._working_open_sar(st, d)
        # Margin used for leveraged futures is notional / leverage; exposure cap uses notional.
        if gross_sar + notional_sar > base * a.max_leverage:
            d.reject("ACCOUNT_EXPOSURE_LIMIT"); return

        open_count = 0 if st.snapshot is None else sum(1 for p in st.snapshot.positions if p.quantity != 0)
        pending_new = {w.instrument for w in st.working.values() if w.intent == Intent.OPEN}
        if pos is None and i not in pending_new and open_count + len(pending_new) >= a.max_open_positions:
            d.reject("MAX_OPEN_POSITIONS"); return
        d.checks_passed.append("exposure")

    @staticmethod
    def risk_base_sar(a: AccountRiskConfig, st: AccountState) -> Decimal:
        if st.current_equity_sar > 0:
            return min(a.allocation_sar, st.current_equity_sar)
        return a.allocation_sar

    def _options_premium_sar(self, st: AccountState, d: RiskDecision) -> Decimal | None:
        total = Decimal("0")
        legs = [] if st.snapshot is None else [(p.instrument, p.quantity, p.avg_price) for p in st.snapshot.positions]
        legs += [(w.instrument, w.quantity, w.limit_price or Decimal("0")) for w in st.working.values()
                 if w.intent == Intent.OPEN]
        for inst, qty, px in legs:
            if inst.market == Market.US_OPTIONS and qty > 0:
                fx = self.config.fx_to_sar.get(inst.currency)
                if fx is None:
                    d.reject("FX_RATE_MISSING")  # fail closed, never count as zero
                    return None
                total += px * qty * inst.multiplier * fx
        return total

    def _working_open_sar(self, st: AccountState, d: RiskDecision) -> Decimal:
        total = Decimal("0")
        for w in st.working.values():
            if w.intent != Intent.OPEN:
                continue
            fx = self.config.fx_to_sar.get(w.instrument.currency)
            px = w.limit_price or w.stop_price
            if fx is None or px is None:
                return Decimal("Infinity")  # unknown pending exposure -> fail closed
            total += px * w.quantity * w.instrument.multiplier * fx
        return total

    def _check_reduce(self, o: OrderRequest, st: AccountState, d: RiskDecision) -> None:
        pos = self._position_for(st, o)
        if pos is None or pos.quantity == 0:
            d.reject("REDUCE_WITHOUT_POSITION"); return
        closes_long = pos.quantity > 0 and o.side == Side.SELL
        closes_short = pos.quantity < 0 and o.side == Side.BUY
        if not (closes_long or closes_short):
            d.reject("REDUCE_WRONG_SIDE"); return
        pending = sum((w.quantity for w in st.working.values()
                       if w.intent == Intent.REDUCE and w.instrument == o.instrument), Decimal("0"))
        if o.quantity + pending > abs(pos.quantity):
            d.reject("REDUCE_EXCEEDS_POSITION"); return
        d.checks_passed.append("reduce_bounds")

    def _gross_exposure_sar(self, st: AccountState) -> Decimal:
        if st.snapshot is None:
            return Decimal("0")
        total = Decimal("0")
        for p in st.snapshot.positions:
            fx = self.config.fx_to_sar.get(p.instrument.currency)
            if fx is None:
                return Decimal("Infinity")  # unknown currency -> fail closed
            total += abs(p.quantity) * p.mark_price * p.instrument.multiplier * fx
        return total

    def _check_leverage_and_short(self, o: OrderRequest, a: AccountRiskConfig, st: AccountState,
                                  d: RiskDecision) -> None:
        ok = True
        if o.leverage < 1:
            d.reject("INVALID_LEVERAGE"); ok = False
        elif o.leverage > 1 and o.instrument.market != Market.CRYPTO_USDM_FUTURES:
            d.reject("LEVERAGE_NOT_ALLOWED_FOR_MARKET"); ok = False
        elif o.leverage > a.max_leverage:
            d.reject("LEVERAGE_LIMIT"); ok = False
        if (
            o.intent == Intent.OPEN
            and o.side == Side.SELL
            and o.instrument.market != Market.US_OPTIONS
            and not a.allow_short
        ):
            d.reject("SHORT_SELLING_DISABLED"); ok = False
        if ok:
            d.checks_passed.append("leverage_short")

    def _check_loss_limits(self, o: OrderRequest, a: AccountRiskConfig, st: AccountState, now: datetime,
                           d: RiskDecision) -> None:
        if st.day_start_equity_sar <= 0 or st.peak_equity_sar <= 0 or st.current_equity_sar <= 0:
            d.reject("EQUITY_UNKNOWN"); return
        if st.equity_as_of is None or now - st.equity_as_of > timedelta(seconds=a.max_reconciliation_age_s):
            d.reject("EQUITY_STALE"); return
        ok = True
        day_loss = (st.day_start_equity_sar - st.current_equity_sar) / st.day_start_equity_sar
        if day_loss >= a.daily_loss_limit_pct:
            d.reject("DAILY_LOSS_LIMIT"); ok = False
        dd = (st.peak_equity_sar - st.current_equity_sar) / st.peak_equity_sar
        if dd >= a.max_drawdown_pct:
            d.reject("MAX_DRAWDOWN"); ok = False
            self.state.engage_kill_switch(f"max drawdown breached on {a.account_id}")
        if ok:
            d.checks_passed.append("loss_limits")

    def _check_averaging_down(self, o: OrderRequest, st: AccountState, d: RiskDecision) -> None:
        """No Martingale / averaging down: never add to a losing position."""
        if o.intent != Intent.OPEN:
            d.checks_passed.append("no_averaging_down"); return
        pos = self._position_for(st, o)
        if pos is not None and pos.quantity != 0:
            same_dir = (pos.quantity > 0 and o.side == Side.BUY) or (pos.quantity < 0 and o.side == Side.SELL)
            if same_dir and pos.unrealized_pnl < 0:
                d.reject("AVERAGING_DOWN_BLOCKED"); return
        d.checks_passed.append("no_averaging_down")

    # --------------------------------------------------------------- record
    def _record(self, o: OrderRequest, st: AccountState, now: datetime) -> None:
        self.state.seen_client_ids.add(o.client_order_id)
        st.working[o.client_order_id] = o
        keep_after = now - timedelta(hours=1)
        self.state.recent_fingerprints = [(f, t) for f, t in self.state.recent_fingerprints if t > keep_after]
        self.state.recent_fingerprints.append((self._fingerprint(o), now))
