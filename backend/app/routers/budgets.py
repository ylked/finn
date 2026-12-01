"""Budgets: plans per account with any number of dated lines, compared with the books."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import Ctx, ctx, writer
from ..budgets import analysis, service
from ..db import get_db

router = APIRouter(prefix="/api/budgets", tags=["budgets"])

Frequency = Literal["once", "week", "month", "quarter", "year"]


class BudgetIn(BaseModel):
    name: str = Field(max_length=80)
    start: dt.date
    end: dt.date
    notes: str | None = None


class BudgetPatch(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    start: dt.date | None = None
    end: dt.date | None = None
    notes: str | None = None


class CopyIn(BaseModel):
    name: str = Field(max_length=80)
    years: int = Field(default=1, ge=-5, le=5)


class LineIn(BaseModel):
    account_id: int
    amount: Decimal
    frequency: Frequency
    start: dt.date
    end: dt.date
    label: str | None = Field(default=None, max_length=120)


class LinesIn(BaseModel):
    lines: list[LineIn] = Field(min_length=1, max_length=500)


class LinePatch(BaseModel):
    account_id: int | None = None
    amount: Decimal | None = None
    frequency: Frequency | None = None
    start: dt.date | None = None
    end: dt.date | None = None
    label: str | None = Field(default=None, max_length=120)


@router.get("")
def list_budgets(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return [analysis.budget_out(b) for b in service.of_ledger(db, c.ledger)]


@router.post("")
def create_budget(body: BudgetIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    b = service.create(db, c.ledger, body.name, body.start, body.end, body.notes)
    db.commit()
    return analysis.budget_out(b)


@router.get("/{bid}")
def get_budget(bid: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """The budget compared with the books: per account and in total, with statistics and forecasts."""
    return analysis.analyse(db, c.ledger, service.get(db, c.ledger, bid))


@router.patch("/{bid}")
def update_budget(bid: int, body: BudgetPatch, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    b = service.update(db, service.get(db, c.ledger, bid), name=body.name, start=body.start, end=body.end,
                       notes=body.notes)
    db.commit()
    return analysis.budget_out(b)


@router.delete("/{bid}")
def delete_budget(bid: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    service.delete(db, service.get(db, c.ledger, bid))
    db.commit()
    return {"ok": True}


@router.post("/{bid}/copy")
def copy_budget(bid: int, body: CopyIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    b = service.copy(db, service.get(db, c.ledger, bid), body.name, body.years)
    db.commit()
    return analysis.budget_out(b)


@router.get("/{bid}/suggestions")
def suggestions(bid: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Lines proposed from the last 12 months for the accounts not planned yet (nothing is saved)."""
    return analysis.suggestions(db, c.ledger, service.get(db, c.ledger, bid))


@router.post("/{bid}/lines")
def add_lines(bid: int, body: LinesIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Add one or several lines, all or none."""
    b = service.get(db, c.ledger, bid)
    lines = [service.add_line(db, b, x.account_id, x.amount, x.frequency, x.start, x.end, x.label) for x in body.lines]
    db.commit()
    return [analysis.line_out(ln) for ln in lines]


@router.patch("/{bid}/lines/{lid}")
def update_line(bid: int, lid: int, body: LinePatch, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    b = service.get(db, c.ledger, bid)
    ln = service.update_line(db, b, service.get_line(db, b, lid), **body.model_dump(exclude_unset=True))
    db.commit()
    return analysis.line_out(ln)


@router.delete("/{bid}/lines/{lid}")
def delete_line(bid: int, lid: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    b = service.get(db, c.ledger, bid)
    service.delete_line(db, service.get_line(db, b, lid))
    db.commit()
    return {"ok": True}
