"""E-mails received by Finn (card notifications): Resend's webhook, and what became of them."""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from .. import resend
from ..auth import Ctx, ctx, writer
from ..books import card_mail
from ..config import get_settings
from ..db import SessionLocal, get_db
from ..models import InboundEmail
from ..worker import worker

router = APIRouter(tags=["mail"])

MAX_BODY = 1_000_000  # metadata only


def _handle(headers, body: bytes) -> None:
    try:
        genuine = resend.verify(headers, body)
    except resend.ResendError as e:
        raise HTTPException(503, str(e)) from e  # Resend tries again later
    if not genuine:
        raise HTTPException(401, "Invalid signature")
    event = json.loads(body)
    if event.get("type") != "email.received":
        return
    with SessionLocal() as db:
        if card_mail.receive(db, event["data"]):
            db.commit()
            worker.wake()


@router.post(resend.WEBHOOK_PATH)
async def webhook(request: Request):
    """Called by Resend; trusted by its signature, not by a session (hence no X-Finn header, see main.py)."""
    if not get_settings().resend_api_key:
        raise HTTPException(404, "Not configured")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise HTTPException(413, "Too large")
    await run_in_threadpool(_handle, request.headers, bytes(body))
    return {"ok": True}


@router.get("/api/mail")
def recent(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    mails = db.scalars(select(InboundEmail).where(InboundEmail.ledger_id == c.ledger.id)
                       .order_by(InboundEmail.id.desc()).limit(20)).all()
    return {"enabled": bool(get_settings().resend_api_key), "webhook_url": resend.webhook_url(),
            "emails": [{"id": m.id, "received_at": m.created_at, "sender": m.sender, "subject": m.subject,
                        "body": m.body, "status": m.status, "error": m.error, "extracted": m.extracted,
                        "transaction_id": m.transaction_id} for m in mails]}


@router.post("/api/mail/{mail_id}/retry")
def retry(mail_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Read an e-mail again that failed or was set aside."""
    m = db.scalar(select(InboundEmail).where(InboundEmail.id == mail_id, InboundEmail.ledger_id == c.ledger.id)
                  .with_for_update())
    if m is None:
        raise HTTPException(404, "E-mail not found")
    if m.status not in ("failed", "ignored"):
        raise HTTPException(409, "Only an e-mail that made no entry can be read again")
    m.status, m.attempts, m.error = "pending", 0, None
    db.commit()
    worker.wake()
    return {"ok": True}
