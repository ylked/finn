"""Background worker for AI jobs.

State lives in the database (transactions.ai_status / receipts.status / inbound_emails.status /
feeds.next_sync_at), so jobs survive
restarts. Rows are claimed with SELECT ... FOR UPDATE SKIP LOCKED, which makes it safe to
run several app replicas.
"""

from __future__ import annotations

import datetime as dt
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, or_, select

from . import history
from .ai.classify import classify_with_ai
from .ai.client import AIError
from .ai.receipts import extract, extract_invoice, try_match
from .config import get_settings
from .db import SessionLocal
from .models import Feed, InboundEmail, Receipt, Transaction

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
FEED_RETRY = dt.timedelta(hours=1)


def _guess_merchant(db, tx: Transaction) -> None:
    """No AI answer: fall back to the text heuristics for the merchant."""
    if tx.merchant_id is None and not tx.merchant_locked:
        from .merchants import Matcher
        from .models import Ledger

        Matcher(db, db.get(Ledger, tx.ledger_id)).detect(tx)


def _classify_one(tx_id: int) -> None:
    s = get_settings()
    with SessionLocal() as db:
        history.act(db, "ai")
        tx = db.scalar(
            select(Transaction)
            .where(Transaction.id == tx_id, Transaction.ai_status == "pending")
            .with_for_update(skip_locked=True)
        )
        if tx is None:
            return
        if not s.ai_enabled:
            tx.ai_status = "skipped"
            _guess_merchant(db, tx)
            db.commit()
            return
        if tx.state != "unclassified":
            tx.ai_status = "done"
            _guess_merchant(db, tx)
            db.commit()
            return
        tx.ai_attempts += 1
        try:
            classify_with_ai(db, tx)
            tx.ai_status = "done"
            _guess_merchant(db, tx)
        except AIError as e:
            log.warning("classification failed for tx %s: %s", tx_id, e)
            tx.ai_reason = f"Erreur IA / AI error: {e}"[:2000]
            if tx.ai_attempts >= MAX_ATTEMPTS:
                tx.ai_status = "failed"
                _guess_merchant(db, tx)
        except Exception:
            log.exception("unexpected classification error for tx %s", tx_id)
            db.rollback()
            with SessionLocal() as db2:
                history.act(db2, "ai")
                t2 = db2.get(Transaction, tx_id)
                if t2:
                    t2.ai_attempts += 1
                    if t2.ai_attempts >= MAX_ATTEMPTS:
                        t2.ai_status = "failed"
                    db2.commit()
            return
        try:
            db.commit()
        except Exception:
            log.exception("classification of tx %s could not be saved", tx_id)
            db.rollback()
            t2 = db.get(Transaction, tx_id)
            if t2:
                t2.ai_status = "failed"
                db.commit()


def _receipt_one(rid: int) -> None:
    s = get_settings()
    with SessionLocal() as db:
        history.act(db, "receipt")
        r = db.scalar(
            select(Receipt).where(Receipt.id == rid, Receipt.status == "pending").with_for_update(skip_locked=True)
        )
        if r is None:
            return
        if not s.vision_enabled:
            r.status = "manual"
            db.commit()
            return
        r.attempts += 1
        try:
            if r.kind == "invoice" and r.invoice_id:
                _read_invoice(db, r)
            else:
                r.extracted = extract(db, r)
                r.error = None
                r.status = "unmatched"
                db.flush()
                try_match(db, r)
        except AIError as e:
            log.warning("receipt %s extraction failed: %s", rid, e)
            r.error = str(e)[:2000]
            if r.attempts >= MAX_ATTEMPTS:
                r.status = "failed"
                if r.invoice_id:
                    from .models import Invoice

                    db.get(Invoice, r.invoice_id).error = r.error
        except Exception as e:
            log.exception("receipt %s unexpected error", rid)
            db.rollback()
            r = db.get(Receipt, rid)
            r.attempts += 1
            r.error = str(e)[:2000]
            if r.attempts >= MAX_ATTEMPTS:
                r.status = "failed"
        db.commit()


def _mail_one(mail_id: int) -> None:
    from .books.card_mail import process

    with SessionLocal() as db:
        history.act(db, "import")
        m = db.scalar(select(InboundEmail).where(InboundEmail.id == mail_id, InboundEmail.status == "pending")
                      .with_for_update(skip_locked=True))
        if m is None:
            return
        try:
            process(db, m)
            m.attempts += 1
            db.commit()
        except Exception as e:  # Resend or the AI out of reach, an unreadable text, a closed period...
            log.warning("e-mail %s could not be booked: %s", mail_id, e)
            db.rollback()
            m = db.get(InboundEmail, mail_id)
            m.attempts += 1
            m.error = str(e)[:2000]
            if m.attempts >= MAX_ATTEMPTS:
                m.status = "failed"
            db.commit()
    worker.wake()  # the new entry may wait for the AI to classify it


def _feed_one(feed_id: int) -> None:
    """Read a bank feed that is due, and enter what is new."""
    from .books import feeds

    with SessionLocal() as db:
        feed = db.get(Feed, feed_id)
        if feed is None:
            return
        kind, error = feed.kind, None
        try:
            got = feeds.fetch(feed)  # network: before any lock
            error = got.connection.error  # what it still lists is good to take
            history.act(db, "import", user_id=feed.created_by)
            feed = db.get(Feed, feed_id, with_for_update=True, populate_existing=True)
            if feed is None or not feed.enabled:
                return
            feeds.store(db, feed, got)
            now = dt.datetime.now(dt.UTC)
            feed.last_sync_at, feed.error = now, error
            feed.next_sync_at = now + dt.timedelta(hours=feed.every_hours)
            db.commit()
        except Exception as e:  # the service or the network is down, a key was revoked, a closed period...
            log.warning("feed %s (%s) failed: %s", feed_id, kind, e)
            db.rollback()
            feed = db.get(Feed, feed_id)
            if feed is not None:
                feed.error, feed.next_sync_at = str(e)[:2000], dt.datetime.now(dt.UTC) + FEED_RETRY
                db.commit()
    worker.wake()  # new entries may wait for the AI


def _read_invoice(db, r: Receipt) -> None:
    """An invoice document: fill the invoice from it and book the debt."""
    from .books.invoices import apply_extraction
    from .models import Invoice, Ledger

    data = extract_invoice(db, r)
    r.extracted = {"merchant": data.get("issuer"), "date": data.get("issue_date"), "total": data.get("total"),
                   "currency": data.get("currency"), "invoice": data}
    r.error = None
    r.status = "matched"  # it belongs to its invoice
    inv = db.get(Invoice, r.invoice_id)
    if inv is not None:
        apply_extraction(db, db.get(Ledger, inv.ledger_id), inv, data)


class Worker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._pool = ThreadPoolExecutor(max_workers=max(1, get_settings().ai_max_concurrency))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="ai-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def wake(self) -> None:
        self._wake.set()

    def _run(self) -> None:
        interval = get_settings().ai_worker_interval
        while not self._stop.is_set():
            try:
                with SessionLocal() as db:
                    retry_before = func.now() - dt.timedelta(minutes=2)
                    tx_ids = db.scalars(
                        select(Transaction.id)
                        .where(
                            Transaction.ai_status == "pending",
                            or_(Transaction.ai_attempts == 0, Transaction.updated_at < retry_before),
                        )
                        .order_by(Transaction.id)
                        .limit(50)
                    ).all()
                    r_ids = db.scalars(
                        select(Receipt.id)
                        .where(Receipt.status == "pending", or_(Receipt.attempts == 0, Receipt.updated_at < retry_before))
                        .order_by(Receipt.id)
                        .limit(10)
                    ).all()
                    mail_ids = db.scalars(
                        select(InboundEmail.id)
                        .where(InboundEmail.status == "pending",
                               or_(InboundEmail.attempts == 0, InboundEmail.updated_at < retry_before))
                        .order_by(InboundEmail.id)
                        .limit(10)
                    ).all()
                    feed_ids = db.scalars(select(Feed.id).where(Feed.enabled, Feed.next_sync_at <= func.now())).all()
                futures = [self._pool.submit(_classify_one, i) for i in tx_ids]
                futures += [self._pool.submit(_receipt_one, i) for i in r_ids]
                futures += [self._pool.submit(_mail_one, i) for i in mail_ids]
                futures += [self._pool.submit(_feed_one, i) for i in feed_ids]
                for f in futures:
                    f.result()
                if len(tx_ids) == 50 or 10 in (len(r_ids), len(mail_ids)):
                    continue  # more work is waiting
            except Exception:
                log.exception("worker loop error")
            self._wake.wait(interval)
            self._wake.clear()


worker = Worker()
