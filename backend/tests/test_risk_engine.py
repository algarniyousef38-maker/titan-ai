from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

from conftest import AAPL, CALL, NOW, make_calendar, make_config, make_state, order, quote
from titan.domain.models import AccountSnapshot, Environment, Instrument, Intent, Market, OrderType, Position, Side
from titan.risk.engine import RiskEngine


def test_valid_paper_order_approved(engine):
    d = engine.evaluate(order(), quote(), NOW)
    assert d.approved, d.reasons


def test_live_order_rejected_when_live_disabled(engine):
    d = engine.evaluate(order(environment=Environment.LIVE), quote(), NOW)
    assert "LIVE_TRADING_DISABLED" in d.reasons


def test_live_order_rejected_when_account_not_live_even_if_global_on():
    cfg = replace(make_config(), live_trading_enabled=True)
    e = RiskEngine(cfg, make_state(), make_calendar())
    d = e.evaluate(order(environment=Environment.LIVE), quote(), NOW)
    assert "ACCOUNT_LIVE_DISABLED" in d.reasons


def test_kill_switch_blocks_open_but_allows_reduce(engine):
    engine.state.engage_kill_switch("test")
    assert "KILL_SWITCH_ENGAGED" in engine.evaluate(order(), quote(), NOW).reasons
    st = engine.state.accounts["ibkr-stk"]
    st.snapshot = replace(st.snapshot, positions=(Position(AAPL, D("2"), D("100"), D("100")),))
    d = engine.evaluate(order(side=Side.SELL, intent=Intent.REDUCE, limit_price=D("100.00"), protective_stop=None),
                        quote(), NOW)
    assert d.approved, d.reasons


def test_kill_switch_release_requires_owner_auth(engine):
    import pytest
    engine.state.engage_kill_switch("x")
    with pytest.raises(PermissionError):
        engine.state.release_kill_switch("guess", lambda t: False)
    engine.state.release_kill_switch("ok", lambda t: t == "ok")
    assert not engine.state.kill_switch


def test_duplicate_client_id_and_fingerprint(engine):
    o = order()
    assert engine.evaluate(o, quote(), NOW).approved
    assert "DUPLICATE_CLIENT_ORDER_ID" in engine.evaluate(o, quote(), NOW).reasons
    same = order()  # new id, identical intent, inside 60s window
    assert "DUPLICATE_ORDER_WITHIN_WINDOW" in engine.evaluate(same, quote(), NOW + timedelta(seconds=5)).reasons
    t = NOW + timedelta(seconds=61)  # window expired: same intent is allowed again
    st = engine.state.accounts["ibkr-stk"]
    st.last_heartbeat = t; st.last_reconciled_at = t
    d = engine.evaluate(order(), quote(ts=t), t)
    assert d.approved, d.reasons

def test_outside_session_blocks_open(engine):
    sunday = NOW + timedelta(days=5)  # Sunday
    d = engine.evaluate(order(), quote(ts=sunday), sunday)
    assert "OUTSIDE_SESSION" in d.reasons


def test_unverified_holiday_year_fails_closed():
    cal = make_calendar(); cal.verified_years = {}
    e = RiskEngine(make_config(), make_state(), cal)
    assert "OUTSIDE_SESSION" in e.evaluate(order(), quote(), NOW).reasons


def test_stale_heartbeat_and_reconciliation(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.last_heartbeat = NOW - timedelta(seconds=31)
    st.reconciliation_ok = False
    d = engine.evaluate(order(), quote(), NOW)
    assert "BROKER_HEARTBEAT_STALE" in d.reasons
    assert "RECONCILIATION_NOT_CURRENT" in d.reasons


def test_quote_checks(engine):
    assert "NO_QUOTE" in engine.evaluate(order(), None, NOW).reasons
    assert "QUOTE_DELAYED" in engine.evaluate(order(), quote(delayed=True), NOW).reasons
    assert "QUOTE_STALE" in engine.evaluate(order(), quote(ts=NOW - timedelta(seconds=11)), NOW).reasons
    assert "SPREAD_TOO_WIDE" in engine.evaluate(order(), quote(bid=D("99"), ask=D("101")), NOW).reasons


def test_slippage_limit(engine):
    d = engine.evaluate(order(limit_price=D("101")), quote(), NOW)
    assert "SLIPPAGE_LIMIT" in d.reasons


def test_protective_stop_required_and_side(engine):
    assert "PROTECTIVE_STOP_REQUIRED" in engine.evaluate(order(protective_stop=None), quote(), NOW).reasons
    assert "PROTECTIVE_STOP_WRONG_SIDE" in engine.evaluate(order(protective_stop=D("101")), quote(), NOW).reasons


def test_risk_per_trade(engine):
    # allocation 2000 SAR, 2% = 40 SAR. 1 share * 20 USD stop distance * 3.75 = 75 SAR
    d = engine.evaluate(order(protective_stop=D("80.05")), quote(), NOW)
    assert "RISK_PER_TRADE_LIMIT" in d.reasons


def test_max_position_exposure(engine):
    # 50% of 2000 SAR = 1000 SAR. 3 shares * 100.05 * 3.75 = 1125 SAR
    d = engine.evaluate(order(quantity=D("3"), protective_stop=D("99")), quote(), NOW)
    assert "MAX_POSITION_EXPOSURE" in d.reasons


def test_short_selling_disabled(engine):
    d = engine.evaluate(order(side=Side.SELL, limit_price=D("100.00"), protective_stop=D("105")), quote(), NOW)
    assert "SHORT_SELLING_DISABLED" in d.reasons


def test_leverage_not_allowed_for_equities(engine):
    assert "LEVERAGE_NOT_ALLOWED_FOR_MARKET" in engine.evaluate(order(leverage=D("2")), quote(), NOW).reasons


def test_daily_loss_limit(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.current_equity_sar = D("1959")  # 2.05% down
    assert "DAILY_LOSS_LIMIT" in engine.evaluate(order(), quote(), NOW).reasons


def test_max_drawdown_engages_kill_switch(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.peak_equity_sar = D("2300"); st.day_start_equity_sar = D("2000"); st.current_equity_sar = D("2000")
    d = engine.evaluate(order(), quote(), NOW)
    assert "MAX_DRAWDOWN" in d.reasons
    assert engine.state.kill_switch


def test_no_averaging_down(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.snapshot = replace(st.snapshot, positions=(Position(AAPL, D("1"), D("110"), D("100")),))
    assert "AVERAGING_DOWN_BLOCKED" in engine.evaluate(order(), quote(), NOW).reasons


def test_reduce_cannot_exceed_or_flip(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.snapshot = replace(st.snapshot, positions=(Position(AAPL, D("1"), D("100"), D("100")),))
    d = engine.evaluate(order(side=Side.SELL, intent=Intent.REDUCE, quantity=D("2"), limit_price=D("100")), quote(), NOW)
    assert "REDUCE_EXCEEDS_POSITION" in d.reasons
    d = engine.evaluate(order(side=Side.BUY, intent=Intent.REDUCE), quote(), NOW)
    assert "REDUCE_WRONG_SIDE" in d.reasons


def test_options_100_sar_cap(engine):
    # 0.20 USD premium * 100 * 3.75 = 75 SAR: allowed
    q = quote(CALL, D("0.19"), D("0.20"))
    ok = engine.evaluate(order(account_id="ibkr-opt", instrument=CALL, limit_price=D("0.20"), protective_stop=None), q, NOW)
    assert ok.approved, ok.reasons
    # 0.30 USD * 100 * 3.75 = 112.5 SAR: over the 100 SAR cap
    q2 = quote(CALL, D("0.29"), D("0.30"))
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=CALL, limit_price=D("0.30"), protective_stop=None), q2, NOW)
    assert "OPTIONS_ALLOCATION_CAP" in d.reasons


def test_options_cap_counts_existing_premium(engine):
    st = engine.state.accounts["ibkr-opt"]
    st.snapshot = replace(st.snapshot, positions=(Position(CALL, D("1"), D("0.20"), D("0.25")),))  # 75 SAR used
    other = Instrument("AAPL 20270115 C 310", Market.US_OPTIONS, "USD", D("100"))
    q = quote(other, D("0.095"), D("0.10"))  # 37.5 SAR -> 112.5 total
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=other, limit_price=D("0.10"), protective_stop=None), q, NOW)
    assert "OPTIONS_ALLOCATION_CAP" in d.reasons


def test_short_options_rejected(engine):
    q = quote(CALL, D("0.19"), D("0.20"))
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=CALL, side=Side.SELL, limit_price=D("0.19"),
                              protective_stop=None), q, NOW)
    assert "SHORT_OPTIONS_NOT_ALLOWED" in d.reasons


def test_options_market_orders_rejected(engine):
    q = quote(CALL, D("0.19"), D("0.20"))
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=CALL, order_type=OrderType.MARKET, limit_price=None,
                              protective_stop=None), q, NOW)
    assert "OPTIONS_REQUIRE_LIMIT_ORDERS" in d.reasons


def test_market_not_enabled(engine):
    btc = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    d = engine.evaluate(order(instrument=btc), quote(btc), NOW)
    assert "MARKET_NOT_ENABLED_FOR_ACCOUNT" in d.reasons


def test_unknown_currency_fails_closed():
    from titan.config import AccountRiskConfig, SystemRiskConfig
    cfg = SystemRiskConfig(accounts=(AccountRiskConfig("bn", "binance", frozenset({Market.CRYPTO_SPOT}), D("500")),))
    st = make_state(); st.accounts["bn"] = st.accounts.pop("ibkr-stk")
    cal = make_calendar(); cal.owner_windows = {Market.CRYPTO_SPOT: None}
    e = RiskEngine(cfg, st, cal)
    btc = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    d = e.evaluate(order(account_id="bn", instrument=btc), quote(btc), NOW)
    assert "FX_RATE_MISSING" in d.reasons  # USDT->SAR is not assumed


def test_unknown_account(engine):
    assert engine.evaluate(order(account_id="nope"), quote(), NOW).reasons == ["UNKNOWN_ACCOUNT"]


def test_engine_is_deterministic():
    results = []
    for _ in range(3):
        e = RiskEngine(make_config(), make_state(), make_calendar())
        o = order(client_order_id="fixed")
        d = e.evaluate(o, quote(), NOW)
        results.append((d.approved, tuple(d.reasons), tuple(d.checks_passed)))
    assert len(set(results)) == 1


def test_exposure_limits_shrink_with_equity_below_allocation(engine):
    """Gemini triage #1: percent limits use min(allocation, current equity)."""
    st = engine.state.accounts["ibkr-stk"]
    a = engine.config.account("ibkr-stk")
    assert engine.evaluate(order(), quote(), NOW).approved
    st.current_equity_sar = a.allocation_sar / 4      # equity fell to a quarter of the allocation
    st.day_start_equity_sar = st.current_equity_sar; st.peak_equity_sar = st.current_equity_sar
    d = engine.evaluate(order(), quote(ts=NOW + timedelta(seconds=61)), NOW + timedelta(seconds=61))
    assert {"RISK_PER_TRADE_LIMIT", "MAX_POSITION_EXPOSURE", "ACCOUNT_EXPOSURE_LIMIT"} & set(d.reasons), d.reasons


def test_risk_base_never_exceeds_allocation(engine):
    st = engine.state.accounts["ibkr-stk"]
    a = engine.config.account("ibkr-stk")
    st.current_equity_sar = a.allocation_sar * 10
    assert RiskEngine.risk_base_sar(a, st) == a.allocation_sar
