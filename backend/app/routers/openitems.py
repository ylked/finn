"""Open items: what people and clients owe me, what I owe, and what settled each item."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..auth import Ctx, ctx, writer
from ..books import openitems
from ..db import get_db

router = APIRouter(prefix="/api/open-items", tags=["open-items"])


@router.get("")
def overview(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return openitems.overview(db, c.ledger)


@router.get("/{account_id}")
def account_items(account_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return openitems.items(db, c.ledger, account_id)


class MatchIn(BaseModel):
    line_ids: list[int] = Field(min_length=2, max_length=200)


@router.post("/match")
def match(body: MatchIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """These lines settle each other (what is owed and what paid it)."""
    mid = openitems.match(db, c.ledger, body.line_ids)
    db.commit()
    return {"match_id": mid}


@router.delete("/match/{match_id}")
def unmatch(match_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    openitems.unmatch(db, c.ledger, match_id)
    db.commit()
    return {"ok": True}
