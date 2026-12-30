"""What an integration provides."""

from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal


class IntegrationError(RuntimeError):
    """The service refused, failed or lost its access to the bank; the message is shown to the user."""


@dataclass(frozen=True)
class RemoteAccount:
    iban: str | None
    name: str


@dataclass(frozen=True)
class RemoteConnection:
    """What transactions are listed for: a bank account, or several the service does not tell apart."""

    id: str
    name: str
    accounts: list[RemoteAccount] = field(default_factory=list)
    as_of: dt.datetime | None = None  # when the service last read the bank
    error: str | None = None


@dataclass(frozen=True)
class RemoteTransaction:
    date: dt.date  # booking date
    amount: Decimal  # signed, as the holder sees it: + money in, - money out
    currency: str
    label: str


class Integration(ABC):
    kind: str  # stored with each feed: never rename
    name: str
    secret_help: dict[str, str]  # locale -> where to find the key

    @abstractmethod
    def connections(self, secret: str) -> list[RemoteConnection]: ...

    @abstractmethod
    def transactions(self, secret: str, connection_id: str) -> list[RemoteTransaction]:
        """The booked transactions the service still lists (all of them each time, in any order)."""
