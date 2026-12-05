from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from titan.config import AccountRiskConfig, SystemRiskConfig
from titan.domain.models import (
    AccountSnapshot, Environment, Instrument, Intent, Market, OptionRight, OrderRequest, OrderType, Quote, Side,
)
from titan.risk.engine import RiskEngine
from titan.risk.state import AccountState, RiskState
from titan.scheduling.sessions import SessionCalendar

# Tuesday 2026-12-08 15:00 UTC = 10:00 New York (EST), inside the US session.
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)

AAPL = Instrument("AAPL", Market.US_EQUITY, "USD")
CALL = Instrument("AAPL 20270115 C 300", Market.US_OPTIONS, "USD", D("100"), OptionRight.CALL, D("300"), "2027-01-15")


def make_config(**over) -> SystemRiskConfig:
    us = AccountRiskConfig("ibkr-stk", "ibkr", frozenset({Market.US_EQUITY}), D("2000"),
                           max_position_pct=D("0.5"), risk_per_trade_pct=D("0.02"), **over)
    opt = AccountRiskConfig("ibkr-opt", "ibkr", frozenset({Market.US_OPTIONS}), D("100"), is_options_allocation=True,
                            max_spread_bps=D("1000"), max_slippage_bps=D("600"))
    return SystemRiskConfig(accounts=(us, opt))


def make_state(equity=D("2000")) -> RiskState:
    st = RiskState()
    for acct in ("ibkr-stk", "ibkr-opt"):
        snap = AccountSnapshot(acct, Environment.PAPER, "SAR", equity, equity, (), NOW, "test")
        st.accounts[acct] = AccountState(equity, equity, equity, snap, NOW, NOW, True, NOW)
    return st


def make_calendar() -> SessionCalendar:
    cal = SessionCalendar()
    cal.verified_years = {Market.US_EQUITY: {2026}, Market.US_OPTIONS: {2026}, Market.SAUDI_EQUITY: {2026}}
    return cal


@pytest.fixture
def engine():
    return RiskEngine(make_config(), make_state(), make_calendar())


_counter = [0]


def order(**kw) -> OrderRequest:
    _counter[0] += 1
    base = dict(client_order_id=f"c{_counter[0]}", account_id="ibkr-stk", environment=Environment.PAPER,
                instrument=AAPL, side=Side.BUY, intent=Intent.OPEN, quantity=D("1"),
                order_type=OrderType.LIMIT, limit_price=D("100.05"), protective_stop=D("95"))
    base.update(kw)
    return OrderRequest(**base)


def quote(inst=AAPL, bid=D("100.00"), ask=D("100.05"), ts=NOW, delayed=False) -> Quote:
    return Quote(inst, bid, ask, None, ts, "test", delayed)
