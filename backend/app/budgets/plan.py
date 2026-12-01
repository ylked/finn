"""How a budget line spreads over time (pure, no database).

A line plans ``amount`` per ``frequency`` from ``start`` to ``end``. Each calendar period (ISO week,
month, quarter, year) gets the amount pro rata of its days inside the line's range, and within a period
the amount is spread evenly over its days: a monthly line from 15 March gives half of March, a line
``once`` spreads its amount over its whole range (give it a short range for a bill on a known date).
"""

from __future__ import annotations

import datetime as dt
import statistics
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

ZERO = Decimal(0)
DAY = dt.timedelta(days=1)


@dataclass(frozen=True)
class Span:
    """A line's plan: what the arithmetic needs of a BudgetLine."""

    amount: Decimal
    frequency: str
    start: dt.date
    end: dt.date


def month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def next_month(d: dt.date) -> dt.date:
    return dt.date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def month_end(d: dt.date) -> dt.date:
    return next_month(d) - DAY


def months(start: dt.date, end: dt.date) -> list[dt.date]:
    """First day of every month from start's to end's."""
    out, d = [], month_start(start)
    while d <= end:
        out.append(d)
        d = next_month(d)
    return out


def add_years(d: dt.date, n: int) -> dt.date:
    """Same day n years later (29 February becomes the 28th)."""
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


def _period_of(frequency: str, d: dt.date) -> tuple[dt.date, dt.date]:
    """The calendar period of this frequency containing d."""
    if frequency == "week":
        first = d - dt.timedelta(days=d.weekday())
        return first, first + dt.timedelta(days=6)
    if frequency == "month":
        return month_start(d), month_end(d)
    if frequency == "quarter":
        first = dt.date(d.year, 3 * ((d.month - 1) // 3) + 1, 1)
        return first, month_end(dt.date(first.year, first.month + 2, 1))
    if frequency == "year":
        return dt.date(d.year, 1, 1), dt.date(d.year, 12, 31)
    raise ValueError(f"unknown frequency {frequency}")


def _periods(s: Span) -> Iterator[tuple[dt.date, dt.date]]:
    if s.frequency == "once":
        yield s.start, s.end
        return
    d = s.start
    while d <= s.end:
        p = _period_of(s.frequency, d)
        yield p
        d = p[1] + DAY


def _days(a: dt.date, b: dt.date) -> int:
    return max(0, (b - a).days + 1)


def planned(s: Span, start: dt.date, end: dt.date) -> Decimal:
    """What the line plans between start and end (inclusive), unrounded."""
    lo, hi = max(s.start, start), min(s.end, end)
    if lo > hi:
        return ZERO
    total = ZERO
    for p0, p1 in _periods(s):
        inside = _days(max(p0, lo), min(p1, hi))
        if inside:
            total += s.amount * inside / _days(p0, p1)
    return total


def total(s: Span) -> Decimal:
    return planned(s, s.start, s.end)


# ---------------------------------------------------------------------------- suggestions


def _ceil(v: Decimal, step: int = 5) -> Decimal:
    return (v / step).to_integral_value(ROUND_CEILING) * step


@dataclass(frozen=True)
class Suggestion:
    frequency: str
    amount: Decimal
    start: dt.date
    end: dt.date
    seen: dt.date | None = None  # the month a one-off was seen in


def suggest(history: dict[dt.date, Decimal], start: dt.date, end: dt.date) -> list[Suggestion]:
    """Lines for one account from its last months (month -> amount, natural sign, missing = 0):
    the median month as a monthly amount over the period, and, for each month clearly above it, the
    excess as a one-off line in the same calendar month of the period (a yearly bill...)."""
    if not history:
        return []
    values = list(history.values())
    med = Decimal(statistics.median(values))
    out = []
    if med > 0:
        out.append(Suggestion("month", _ceil(med), start, end))
    for m, v in sorted(history.items()):
        excess = v - med
        if excess <= max(Decimal(50), med / 2):
            continue
        same = next((x for x in months(start, end) if x.month == m.month), None)
        if same is not None:
            out.append(Suggestion("once", _ceil(excess), max(same, start), min(month_end(same), end), seen=m))
    return out
