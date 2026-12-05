from decimal import Decimal as D

import pytest

from titan import config
from titan.config import AccountRiskConfig, ConfigError, SystemRiskConfig
from titan.domain.models import Market


def acct(i, amt, markets=frozenset({Market.US_EQUITY}), **kw):
    return AccountRiskConfig(i, "ibkr", markets, D(amt), **kw)


def test_hard_caps_values():
    assert config.PLANNING_CAPITAL_SAR == D("5000")
    assert config.IBKR_OPTIONS_MAX_SAR == D("100")
    assert config.WITHDRAWALS_ALLOWED is False
    assert config.AUTO_TRANSFERS_ALLOWED is False
    assert config.LIVE_TRADING_DEFAULT is False


def test_total_allocation_cannot_exceed_planning_capital():
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(acct("a", "3000"), acct("b", "2001")))


def test_options_allocation_cannot_exceed_100_sar():
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(acct("o", "101", frozenset({Market.US_OPTIONS}), is_options_allocation=True),))


def test_options_must_use_dedicated_bucket():
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(acct("o", "50", frozenset({Market.US_OPTIONS})),))


def test_leverage_only_for_futures():
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(acct("s", "100", max_leverage=D("2")),))
    SystemRiskConfig(accounts=(acct("f", "100", frozenset({Market.CRYPTO_USDM_FUTURES}), max_leverage=D("2")),))


def test_live_disabled_by_default():
    cfg = SystemRiskConfig(accounts=(acct("a", "100"),))
    assert cfg.live_trading_enabled is False
    assert cfg.accounts[0].live_enabled is False


def test_duplicate_account_ids_rejected():
    with pytest.raises(ConfigError):
        SystemRiskConfig(accounts=(acct("a", "1"), acct("a", "1")))
