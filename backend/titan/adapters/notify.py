"""Notification adapters. Telegram is enabled only after the owner stores
a bot token and chat id in the credential store."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from enum import Enum


class EventKind(str, Enum):
    ORDER_SUBMITTED = "order_submitted"
    ORDER_FILLED = "order_filled"
    ORDER_PARTIAL = "order_partial"
    ORDER_REJECTED = "order_rejected"
    POSITION_CLOSED = "position_closed"
    RISK_BREACH = "risk_breach"
    CRITICAL_ERROR = "critical_error"
    API_FAILURE = "api_failure"
    DAILY_REPORT = "daily_report"


@dataclass(frozen=True)
class Notification:
    kind: EventKind
    title: str
    body: str
    ts: datetime
    simulated: bool  # paper events are labelled so they are never read as real trades

    def render(self) -> str:
        tag = "[PAPER] " if self.simulated else "[LIVE] "
        return f"{tag}{self.title}\n{self.body}"


class Notifier(ABC):
    @abstractmethod
    def send(self, n: Notification) -> None: ...


class MemoryNotifier(Notifier):
    """Collects notifications in memory (tests, dashboard feed)."""

    def __init__(self):
        self.sent: list[Notification] = []

    def send(self, n: Notification) -> None:
        self.sent.append(n)
