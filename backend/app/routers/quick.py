"""Quick entries from the app: an amount and a few words, the rest is guessed (see books/quick.py)."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..accounting import get_setting
from ..auth import Ctx, ctx, writer
from ..books import quick
from ..db import get_db
from ..worker import worker

router = APIRouter(prefix="/api/quick", tags=["quick"])


class QuickIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    amount: Decimal | None = None
    date: dt.date | None = None
    account_id: int | None = None
    category_id: int | None = None
    income: bool = False


@router.get("")
def overview(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """The default payment account and the last different things entered by hand."""
    return {"account_id": get_setting(c.ledger, "quick_account_id"), "recent": quick.recent(db, c.ledger)}


@router.get("/guess")
def guess(text: str, income: bool = False, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """The account this text would go to, from the merchant's last entries (none: rules or the AI decide)."""
    found = quick.guess(db, c.ledger, text, income=income)
    db.rollback()  # reading only: a catalog merchant recognised on the way is not kept
    return {"category_id": found[0].id, "category": found[0].name, "from": found[1]} if found else None


@router.post("")
def add(body: QuickIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    tx, how = quick.add(db, c.ledger, text=body.text, amount=body.amount, date=body.date, account_id=body.account_id,
                        category_id=body.category_id, income=body.income, user_id=c.user.id)
    db.commit()
    if how == "ai":
        worker.wake()
    return {"id": tx.id, "classified": how}
