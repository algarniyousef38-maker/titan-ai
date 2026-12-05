"""Mutable risk state. Owned by the risk engine process only."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable
from decimal import Decimal

from titan.domain.models import AccountSnapshot, OrderRequest


@dataclass
class AccountState:
    day_start_equity_sar: Decimal
    peak_equity_sar: Decimal
    current_equity_sar: Decimal
    snapshot: AccountSnapshot | None = None
    last_heartbeat: datetime | None = None
    last_reconciled_at: datetime | None = None
    reconciliation_ok: bool = False
    equity_as_of: datetime | None = None
    # approved orders not yet in a terminal state; counted in exposure checks
    working: dict[str, OrderRequest] = field(default_factory=dict)


@dataclass
class RiskState:
    accounts: dict[str, AccountState] = field(default_factory=dict)
    kill_switch: bool = False
    kill_reason: str | None = None
    seen_client_ids: set[str] = field(default_factory=set)
    recent_fingerprints: list[tuple[str, datetime]] = field(default_factory=list)

    def engage_kill_switch(self, reason: str) -> None:
        self.kill_switch = True
        self.kill_reason = reason

    def release_kill_switch(self, owner_token: str, verify_owner: Callable[[str], bool]) -> None:
        """Only an authenticated owner action releases the kill switch.

        `verify_owner` checks the token against a secret held in the OS
        credential store (see titan.security.secrets). Agents never receive
        that secret, so they have no path to call this successfully.
        """
        if not verify_owner(owner_token):
            raise PermissionError("kill switch release requires owner authentication")
        self.kill_switch = False
        self.kill_reason = None
