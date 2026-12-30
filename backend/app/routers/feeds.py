"""Bank feeds: connect an online service, link it to an account, see and trigger its syncs."""

from __future__ import annotations

import datetime as dt
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import vault
from ..auth import Ctx, ctx, writer
from ..books import feeds as svc
from ..db import get_db
from ..integrations import INTEGRATIONS, Integration, IntegrationError, RemoteConnection
from ..models import Account, Feed, FeedItem
from ..worker import worker

router = APIRouter(prefix="/api/feeds", tags=["feeds"])

LISTED = 30


class Key(BaseModel):
    kind: str
    secret: str = Field(min_length=8, max_length=1000)


class FeedIn(Key):
    remote_id: str
    account_id: int
    every_hours: Literal[12, 24] = 12


class FeedPatch(BaseModel):
    enabled: bool | None = None
    every_hours: Literal[12, 24] | None = None
    secret: str | None = Field(default=None, min_length=8, max_length=1000)


def _service(kind: str) -> Integration:
    if kind not in INTEGRATIONS:
        raise HTTPException(422, "Unknown integration")
    return INTEGRATIONS[kind]


def _connections(kind: str, secret: str) -> list[RemoteConnection]:
    try:
        return _service(kind).connections(secret.strip())
    except IntegrationError as e:
        raise HTTPException(422, str(e)) from e


def _feed(db: Session, c: Ctx, feed_id: int) -> Feed:
    f = db.scalar(select(Feed).where(Feed.id == feed_id, Feed.ledger_id == c.ledger.id).with_for_update())
    if f is None:
        raise HTTPException(404, "Feed not found")
    return f


def _out(db: Session, f: Feed) -> dict:
    items = db.scalars(select(FeedItem).where(FeedItem.feed_id == f.id, FeedItem.status.in_(("booked", "linked")))
                       .order_by(FeedItem.date.desc(), FeedItem.id.desc()).limit(LISTED)).all()
    counts = dict(db.execute(select(FeedItem.status, func.count()).where(FeedItem.feed_id == f.id)
                             .group_by(FeedItem.status)).all())
    # listed by the service but on no statement of the account: worth a look
    odd = db.scalars(select(FeedItem).where(FeedItem.feed_id == f.id, FeedItem.status == "skipped",
                                            FeedItem.note.in_(("not_on_statement", "currency")))
                     .order_by(FeedItem.date.desc(), FeedItem.id.desc()).limit(LISTED)).all()

    def item(i: FeedItem) -> dict:
        return {"id": i.id, "date": i.date, "amount": i.amount, "currency": i.currency, "label": i.label,
                "status": i.status, "note": i.note, "transaction_id": i.transaction_id}

    return {"id": f.id, "kind": f.kind, "service": INTEGRATIONS[f.kind].name if f.kind in INTEGRATIONS else f.kind,
            "remote_name": f.remote_name, "remote_accounts": f.remote_accounts, "account_id": f.account_id,
            "enabled": f.enabled, "every_hours": f.every_hours, "next_sync_at": f.next_sync_at,
            "last_sync_at": f.last_sync_at, "as_of": f.as_of, "error": f.error,
            "syncing": f.enabled and f.next_sync_at <= dt.datetime.now(dt.UTC),
            "counts": counts, "items": [item(i) for i in items], "skipped": [item(i) for i in odd]}


@router.get("")
def list_feeds(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    rows = db.scalars(select(Feed).where(Feed.ledger_id == c.ledger.id).order_by(Feed.id)).all()
    return {"services": [{"kind": s.kind, "name": s.name, "secret_help": s.secret_help} for s in INTEGRATIONS.values()],
            "feeds": [_out(db, f) for f in rows]}


@router.post("/connections")
def connections(body: Key, c: Ctx = Depends(writer)):
    """What a key gives access to, to choose from. The key is not stored."""
    return [{"id": r.id, "name": r.name, "error": r.error, "accounts": [{"iban": a.iban, "name": a.name} for a in r.accounts]}
            for r in _connections(body.kind, body.secret)]


@router.post("")
def create(body: FeedIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    acc = db.get(Account, body.account_id)
    if acc is None or acc.ledger_id != c.ledger.id or acc.is_group or not acc.is_active or acc.kind not in ("bank", "credit_card"):
        raise HTTPException(422, "Choose an active bank or card account")
    remote = next((r for r in _connections(body.kind, body.secret) if r.id == body.remote_id), None)
    if remote is None:
        raise HTTPException(422, "Connection not found")
    if db.scalar(select(Feed.id).where(Feed.ledger_id == c.ledger.id, Feed.kind == body.kind, Feed.remote_id == remote.id)):
        raise HTTPException(409, "This connection is already linked")
    f = Feed(ledger_id=c.ledger.id, account_id=acc.id, kind=body.kind, secret=vault.seal(body.secret.strip()),
             remote_id=remote.id, every_hours=body.every_hours, start_date=dt.date.today(), created_by=c.user.id)
    svc.describe(f, remote)
    db.add(f)
    db.commit()
    worker.wake()
    return _out(db, f)


@router.patch("/{feed_id}")
def update(feed_id: int, body: FeedPatch, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    f = _feed(db, c, feed_id)
    if body.secret is not None:
        if f.remote_id not in {r.id for r in _connections(f.kind, body.secret)}:
            raise HTTPException(422, "This key does not give access to this connection")
        f.secret = vault.seal(body.secret.strip())
        f.next_sync_at = dt.datetime.now(dt.UTC)
    if body.enabled is not None:
        f.enabled = body.enabled
    if body.every_hours is not None:
        f.every_hours = body.every_hours
        if f.last_sync_at and f.error is None:
            f.next_sync_at = f.last_sync_at + dt.timedelta(hours=body.every_hours)
    db.commit()
    worker.wake()
    return _out(db, f)


@router.post("/{feed_id}/sync")
def sync_now(feed_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    f = _feed(db, c, feed_id)
    if not f.enabled:
        raise HTTPException(409, "This feed is paused")
    f.next_sync_at = dt.datetime.now(dt.UTC)
    db.commit()
    worker.wake()
    return _out(db, f)


@router.delete("/{feed_id}")
def delete(feed_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Disconnect: the key is forgotten; the entries already made stay."""
    db.delete(_feed(db, c, feed_id))
    db.commit()
    return {"ok": True}
