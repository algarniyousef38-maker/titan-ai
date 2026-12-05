"""Regression tests for findings from the five-reviewer architecture review (ADR-001)."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D

import pytest

from conftest import AAPL, CALL, NOW, order, quote
from titan.adapters.binance import BinanceAdapter, UnsafeApiKey
from titan.config import AccountRiskConfig, ConfigError, SystemRiskConfig
from titan.domain.models import Environment, Instrument, Intent, Market, OrderType, Position, Side


def _hold(engine, qty="2"):
    st = engine.state.accounts["ibkr-stk"]
    st.snapshot = replace(st.snapshot, positions=(Position(AAPL, D(qty), D("100"), D("100")),))
    return st


def test_reduce_allowed_without_quote_outside_session_and_stale_reconciliation(engine):
    st = _hold(engine)
    sunday = NOW + timedelta(days=5)
    st.last_heartbeat = sunday
    st.reconciliation_ok = False
    d = engine.evaluate(order(side=Side.SELL, intent=Intent.REDUCE, order_type=OrderType.MARKET,
                              limit_price=None, protective_stop=None), None, sunday)
    assert d.approved, d.reasons


def test_retried_exit_not_blocked_by_duplicate_window(engine):
    _hold(engine)
    mk = lambda: order(side=Side.SELL, intent=Intent.REDUCE, quantity=D("1"), limit_price=D("100"), protective_stop=None)
    assert engine.evaluate(mk(), quote(), NOW).approved
    assert engine.evaluate(mk(), quote(), NOW + timedelta(seconds=2)).approved


def test_working_reduce_orders_cannot_oversell(engine):
    _hold(engine)
    mk = lambda: order(side=Side.SELL, intent=Intent.REDUCE, quantity=D("2"), limit_price=D("100"), protective_stop=None)
    assert engine.evaluate(mk(), quote(), NOW).approved
    assert "REDUCE_EXCEEDS_POSITION" in engine.evaluate(mk(), quote(), NOW).reasons


def test_working_options_count_toward_100_sar_cap(engine):
    q = quote(CALL, D("0.19"), D("0.20"))
    first = order(account_id="ibkr-opt", instrument=CALL, limit_price=D("0.20"), protective_stop=None)
    assert engine.evaluate(first, q, NOW).approved  # 75 SAR working
    other = Instrument("AAPL 20270115 C 310", Market.US_OPTIONS, "USD", D("100"))
    q2 = quote(other, D("0.095"), D("0.10"))
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=other, limit_price=D("0.10"), protective_stop=None), q2, NOW)
    assert "OPTIONS_ALLOCATION_CAP" in d.reasons
    engine.order_terminal("ibkr-opt", first.client_order_id)  # e.g. cancelled
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=other, limit_price=D("0.10"), protective_stop=None), q2, NOW)
    assert d.approved, d.reasons


def test_options_stop_orders_rejected(engine):
    q = quote(CALL, D("0.19"), D("0.20"))
    d = engine.evaluate(order(account_id="ibkr-opt", instrument=CALL, order_type=OrderType.STOP, limit_price=None,
                              stop_price=D("0.2"), protective_stop=None), q, NOW)
    assert "OPTIONS_REQUIRE_LIMIT_ORDERS" in d.reasons


def test_equity_unknown_or_stale_blocks_open(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.equity_as_of = NOW - timedelta(seconds=301)
    assert "EQUITY_STALE" in engine.evaluate(order(), quote(), NOW).reasons
    st.equity_as_of = NOW; st.peak_equity_sar = D("0")
    assert "EQUITY_UNKNOWN" in engine.evaluate(order(), quote(), NOW).reasons


def test_monitor_engages_kill_switch_without_orders(engine):
    st = engine.state.accounts["ibkr-stk"]
    st.peak_equity_sar = D("2300")
    assert engine.monitor(NOW) == ["ibkr-stk"]
    assert engine.state.kill_switch


def test_config_ceilings():
    mk = lambda **kw: SystemRiskConfig(accounts=(AccountRiskConfig("a", "ibkr", frozenset({Market.US_EQUITY}), D("100"), **kw),))
    for kw in ({"daily_loss_limit_pct": D("0.06")}, {"max_drawdown_pct": D("0.25")},
               {"risk_per_trade_pct": D("0.05")}, {"max_quote_age_s": 600}):
        with pytest.raises(ConfigError):
            mk(**kw)
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(AccountRiskConfig("f", "binance", frozenset({Market.CRYPTO_USDM_FUTURES}), D("100"),
                                                     max_leverage=D("5")),))
    # options bucket may risk 100% of premium per trade
    SystemRiskConfig(accounts=(AccountRiskConfig("o", "ibkr", frozenset({Market.US_OPTIONS}), D("100"),
                                                 is_options_allocation=True, risk_per_trade_pct=D("1"),
                                                 max_position_pct=D("1")),))


def test_fx_table_is_immutable():
    cfg = SystemRiskConfig(accounts=())
    with pytest.raises(TypeError):
        cfg.fx_to_sar["USDT"] = D("3.75")


def test_binance_verify_key_fails_closed():
    a = BinanceAdapter(Environment.PAPER)
    good = {"enableWithdrawals": False, "ipRestrict": True, "enableReading": True, "enableFutures": False}
    a.verify_key(good, {Market.CRYPTO_SPOT})
    assert a.status().value == "ready"
    with pytest.raises(UnsafeApiKey):
        a.verify_key({**good, "enableFutures": True}, {Market.CRYPTO_SPOT})
    assert a.status().value == "not_configured"
