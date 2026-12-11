from decimal import Decimal as D

import pytest

from conftest import AAPL, NOW, make_calendar, make_config, make_state, order, quote
from titan.adapters.base import AdapterStatus, AdapterUnavailable, BrokerAdapter
from titan.adapters.binance import UnsafeApiKey, assert_key_restrictions_safe
from titan.adapters.ibkr import IBKRAdapter
from titan.adapters.notify import MemoryNotifier
from titan.adapters.paper import PaperBroker
from titan.adapters.saudi import SahmkDataAdapter, SaudiBrokerAdapter
from titan.domain.models import Environment
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine
from titan.security.secrets import SecretStore, redact


class FakeKeyring:
    def __init__(self): self.d = {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[(s, u)] = p


def test_no_fund_movement_methods_on_brokers():
    forbidden = {"withdraw", "transfer", "universal_transfer", "internal_transfer", "move_funds"}
    for cls in [BrokerAdapter, IBKRAdapter, PaperBroker, SaudiBrokerAdapter]:
        names = {n.lower() for n in dir(cls)}
        assert not any(f in n for n in names for f in forbidden), cls


def test_binance_key_restrictions():
    safe = {"enableWithdrawals": False, "ipRestrict": True, "enableInternalTransfer": False,
            "permitsUniversalTransfer": False}
    assert_key_restrictions_safe(safe)
    for bad in ({**safe, "enableWithdrawals": True}, {**safe, "ipRestrict": False},
                {**safe, "permitsUniversalTransfer": True}, {}):
        with pytest.raises(UnsafeApiKey):
            assert_key_restrictions_safe(bad)


def test_ibkr_port_environment_separation():
    IBKRAdapter(Environment.PAPER, 4002)
    with pytest.raises(ValueError):
        IBKRAdapter(Environment.PAPER, 4001)
    with pytest.raises(ValueError):
        IBKRAdapter(Environment.LIVE, 7497)
    with pytest.raises(ValueError):
        IBKRAdapter(Environment.PAPER, 4002, host="10.0.0.5")


def test_saudi_execution_unavailable_and_sahmk_needs_key():
    b = SaudiBrokerAdapter()
    assert b.status() == AdapterStatus.UNAVAILABLE
    with pytest.raises(AdapterUnavailable):
        b.place_order(order())
    s = SahmkDataAdapter(SecretStore(FakeKeyring()))
    assert s.status() == AdapterStatus.NOT_CONFIGURED
    assert s.capabilities().execution is False


def test_secret_store_repr_and_redact():
    kr = FakeKeyring()
    ss = SecretStore(kr)
    ss.set("binance_secret", "abc123SECRET")
    assert "abc123" not in repr(ss)
    assert redact("sig=abc123SECRET&x=1", ["abc123SECRET"]) == "sig=***&x=1"


def test_gateway_paper_flow_labels_simulated():
    engine = RiskEngine(make_config(), make_state(), make_calendar())
    broker = PaperBroker("ibkr-stk", "USD", D("500"), lambda o: quote(), lambda: NOW)
    notes = MemoryNotifier()
    audit = []
    gw = ExecutionGateway(engine, {"ibkr-stk": broker}, notes, lambda k, p: audit.append((k, p)))
    r = gw.submit(order(limit_price=D("100.20")), quote(), NOW)  # marketable after 5 bps paper slippage
    assert r.decision.approved and r.event is not None
    assert r.event.simulated is True and r.event.environment == Environment.PAPER
    assert notes.sent[-1].render().startswith("[PAPER]")
    assert broker.positions[AAPL].quantity == D("1")
    assert broker.events[-1].avg_fill_price > quote().ask  # paper fills never at mid
    # rejected order is notified and never reaches broker
    r2 = gw.submit(order(protective_stop=None), quote(), NOW)
    assert not r2.decision.approved and r2.event is None
    assert len(broker.events) == 1
    assert [k for k, _ in audit].count("risk_decision") == 2


def test_gateway_refuses_environment_mismatch():
    from dataclasses import replace
    cfg = replace(make_config(), live_trading_enabled=True)
    cfg = replace(cfg, accounts=tuple(replace(a, live_enabled=True) for a in cfg.accounts))
    engine = RiskEngine(cfg, make_state(), make_calendar())
    broker = PaperBroker("ibkr-stk", "USD", D("500"), lambda o: quote(), lambda: NOW)
    gw = ExecutionGateway(engine, {"ibkr-stk": broker}, MemoryNotifier(), lambda k, p: None)
    r = gw.submit(order(environment=Environment.LIVE), quote(), NOW)
    assert "NO_BROKER_FOR_ACCOUNT_ENVIRONMENT" in r.decision.reasons
    assert broker.events == []


def test_logging_filter_scrubs_secrets(caplog):
    import logging
    from titan.security.secrets import RedactingFilter
    f = RedactingFilter(["s3cr3tvalue"])
    log = logging.getLogger("titan.test")
    log.addFilter(f)
    with caplog.at_level(logging.INFO, logger="titan.test"):
        log.info("GET /api/v3/order?symbol=BTCUSDT&signature=abcdef&x=1 key %s", "s3cr3tvalue")
        log.info("headers {'X-API-Key': 'k123', 'Accept': 'json'}")
    text = caplog.text
    assert "abcdef" not in text and "s3cr3tvalue" not in text and "k123" not in text
    assert "signature=***" in text
