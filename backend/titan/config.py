"""Risk configuration and hard capital caps.

HARD CAPS are code constants. Configuration files can only tighten them,
never loosen them. Changing a hard cap requires a code change, a version
bump and a passing test suite (see docs/ARCHITECTURE.md §2.2 and
docs/decisions/ADR-001-architecture-review.md).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType

from titan.domain.models import Market

# ---- Owner-defined hard caps (from the project brief) -----------------
PLANNING_CAPITAL_SAR = Decimal("5000")
IBKR_OPTIONS_MAX_SAR = Decimal("100")
WITHDRAWALS_ALLOWED = False
AUTO_TRANSFERS_ALLOWED = False
LIVE_TRADING_DEFAULT = False

# SAMA's official USD/SAR peg. Used only when no live FX quote is supplied
# for USD. Any other currency (including USDT) needs an explicit rate.
USD_SAR_PEG = Decimal("3.75")

# Ceilings on soft limits: config may set anything up to these, never above.
CEILINGS = {
    "daily_loss_limit_pct": Decimal("0.05"),
    "max_drawdown_pct": Decimal("0.20"),
    "risk_per_trade_pct": Decimal("0.02"),   # not applied to the options bucket (premium = max loss)
}
MAX_FUTURES_LEVERAGE = Decimal("3")
MAX_AGE_S = {"max_quote_age_s": 60, "max_heartbeat_age_s": 120, "max_reconciliation_age_s": 900}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class AccountRiskConfig:
    account_id: str
    broker: str                         # "ibkr", "binance", "saudi_broker", "paper"
    markets: frozenset[Market]
    allocation_sar: Decimal             # capital the owner assigned to automation
    is_options_allocation: bool = False  # True for the IBKR options bucket
    live_enabled: bool = False
    max_position_pct: Decimal = Decimal("0.20")     # of allocation, per instrument
    risk_per_trade_pct: Decimal = Decimal("0.01")   # loss-to-stop / allocation
    daily_loss_limit_pct: Decimal = Decimal("0.02")
    max_drawdown_pct: Decimal = Decimal("0.10")
    max_leverage: Decimal = Decimal("1")            # 1 = no leverage
    allow_short: bool = False
    max_spread_bps: Decimal = Decimal("50")
    max_slippage_bps: Decimal = Decimal("30")
    max_quote_age_s: int = 10
    max_heartbeat_age_s: int = 30
    max_reconciliation_age_s: int = 300
    duplicate_window_s: int = 60
    max_open_positions: int = 5


@dataclass(frozen=True)
class SystemRiskConfig:
    accounts: tuple[AccountRiskConfig, ...]
    live_trading_enabled: bool = LIVE_TRADING_DEFAULT
    fx_to_sar: dict[str, Decimal] = field(default_factory=lambda: {"SAR": Decimal("1"), "USD": USD_SAR_PEG})

    def __post_init__(self) -> None:
        validate(self)
        object.__setattr__(self, "fx_to_sar", MappingProxyType(dict(self.fx_to_sar)))

    def account(self, account_id: str) -> AccountRiskConfig | None:
        for a in self.accounts:
            if a.account_id == account_id:
                return a
        return None


def validate(cfg: SystemRiskConfig) -> None:
    """Reject any configuration that loosens a hard cap."""
    ids = [a.account_id for a in cfg.accounts]
    if len(ids) != len(set(ids)):
        raise ConfigError("duplicate account_id")
    total = sum((a.allocation_sar for a in cfg.accounts), Decimal("0"))
    if total > PLANNING_CAPITAL_SAR:
        raise ConfigError(f"total allocation {total} SAR exceeds planning capital {PLANNING_CAPITAL_SAR} SAR")
    for a in cfg.accounts:
        if a.allocation_sar < 0:
            raise ConfigError(f"{a.account_id}: negative allocation")
        if a.is_options_allocation and a.allocation_sar > IBKR_OPTIONS_MAX_SAR:
            raise ConfigError(f"{a.account_id}: options allocation exceeds {IBKR_OPTIONS_MAX_SAR} SAR hard cap")
        if Market.US_OPTIONS in a.markets and not a.is_options_allocation:
            raise ConfigError(f"{a.account_id}: US options must use the dedicated options allocation")
        if a.max_leverage < 1:
            raise ConfigError(f"{a.account_id}: max_leverage must be >= 1")
        if a.max_leverage > 1 and Market.CRYPTO_USDM_FUTURES not in a.markets:
            raise ConfigError(f"{a.account_id}: leverage is only configurable for USD-M futures accounts")
        if a.max_leverage > MAX_FUTURES_LEVERAGE:
            raise ConfigError(f"{a.account_id}: leverage above {MAX_FUTURES_LEVERAGE}x ceiling")
        for name in ("max_position_pct", "risk_per_trade_pct", "daily_loss_limit_pct", "max_drawdown_pct"):
            v = getattr(a, name)
            if not (Decimal("0") < v <= Decimal("1")):
                raise ConfigError(f"{a.account_id}: {name} must be in (0, 1]")
            ceiling = CEILINGS.get(name)
            if ceiling is not None and v > ceiling and not (name == "risk_per_trade_pct" and a.is_options_allocation):
                raise ConfigError(f"{a.account_id}: {name}={v} exceeds ceiling {ceiling}")
        for name, mx in MAX_AGE_S.items():
            if not (0 < getattr(a, name) <= mx):
                raise ConfigError(f"{a.account_id}: {name} must be in (0, {mx}]")
    for ccy, rate in cfg.fx_to_sar.items():
        if not isinstance(rate, Decimal) or rate <= 0:
            raise ConfigError(f"fx_to_sar[{ccy}] must be a positive Decimal")
    if WITHDRAWALS_ALLOWED or AUTO_TRANSFERS_ALLOWED:  # pragma: no cover - guarded by tests
        raise ConfigError("withdrawals/transfers must stay disabled")
