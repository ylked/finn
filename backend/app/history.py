"""Entry history, undo and closed (reconciled) periods.

Every change to an entry — its lines, state, date, description, "off statement" flag, creation or
deletion — is recorded in ``transaction_events`` with who did it (``actor``) and the entry before and
after. This is done centrally, from the SQLAlchemy session, so no code path can change an entry
without leaving a trace:

- ``before_flush``: the first time an entry is touched in a session, its state as stored in the
  database is captured (``before``);
- ``before_commit``: the entry as it is now (``after``) is compared with ``before``; when they differ
  an event is written — unless the change touches a closed period, which is refused.

Who: never guessed. Each entry point declares the session's actor with ``act(db, actor)`` — "user"
(browser, personal token), "assistant" (MCP tools), "ai" / "receipt" (background worker), or whatever a
maintenance script states — and operations can refine it per entry with ``mark(db, tx, actor, note)``
(rule, import, merge, invoice). A commit that changes an entry with no declared actor is refused.

Closed periods: an account reconciled up to a date (``Account.reconciled_until``) cannot have
entries on or before that date created, deleted, re-dated or changed on that account (amount,
statement link, off-statement flag) until the period is reopened. Automatic processes (AI, rules,
receipts) never change confirmed entries either.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from .models import Account, JournalLine, Transaction, TransactionEvent

AUTOMATIC = {"ai", "rule", "receipt"}  # may never change a confirmed entry


class PeriodClosed(ValueError):
    """A change would modify a reconciled (closed) period."""


class ConfirmedEntry(ValueError):
    """An automatic process tried to change a confirmed entry."""


# ----------------------------------------------------------------------------- snapshots
def _snap_db(db: Session, tx_id: int) -> dict | None:
    """The entry as stored in the database (plain columns: not the in-memory, possibly modified objects)."""
    row = db.execute(
        select(Transaction.date, Transaction.description, Transaction.state, Transaction.source,
               Transaction.off_statement, Transaction.ledger_id).where(Transaction.id == tx_id)
    ).first()
    if row is None:
        return None
    lines = db.execute(
        select(JournalLine.account_id, JournalLine.amount, JournalLine.memo, JournalLine.bank_entry_id,
               JournalLine.invoice_id, JournalLine.match_id, JournalLine.orig_amount, JournalLine.orig_currency)
        .where(JournalLine.transaction_id == tx_id)
        .order_by(JournalLine.position, JournalLine.id)
    ).all()
    return {
        "date": row.date.isoformat(), "description": row.description, "state": row.state, "source": row.source,
        "off_statement": bool(row.off_statement), "ledger_id": row.ledger_id,
        "lines": [{"account_id": x.account_id, "amount": str(x.amount), "memo": x.memo, "bank_entry_id": x.bank_entry_id,
                   "invoice_id": x.invoice_id, "match_id": x.match_id, "orig_amount": str(x.orig_amount) if x.orig_amount is not None else None,
                   "orig_currency": x.orig_currency} for x in lines],
    }


def _key(s: dict | None) -> tuple | None:
    """What counts as a change (memo, invoice links and matches included, order of lines not)."""
    if s is None:
        return None
    lines = sorted((x["account_id"], x["amount"], x["memo"] or "", x["bank_entry_id"] or 0, x["invoice_id"] or 0,
                    x.get("match_id") or 0)
                   for x in s["lines"])
    return (s["date"], s["description"], s["state"], s["off_statement"], tuple(lines))


def _info(db: Session) -> dict:
    return db.info.setdefault("history", {"before": {}, "new": [], "marks": {}})


def mark(db: Session, tx: Transaction, actor: str | None = None, note: str | None = None) -> None:
    """Say who is changing ``tx`` and why (the latest mark wins; notes accumulate)."""
    m = _info(db)["marks"].setdefault(id(tx), {"actor": None, "notes": []})
    if actor:
        m["actor"] = actor
    if note and note not in m["notes"]:
        m["notes"].append(note)


class MissingActor(RuntimeError):
    """An entry was changed by code that did not say who it acts for."""


def act(db: Session, actor: str, *, user_id: int | None = None, note: str | None = None) -> None:
    """Declare who the session's changes are made by (and optionally why, for every entry changed)."""
    db.info["actor"] = actor
    if user_id is not None:
        db.info["user_id"] = user_id
    if note:
        db.info["actor_note"] = note


# ----------------------------------------------------------------------------- session hooks
def _touched(session: Session) -> set[Transaction]:
    txs: set[Transaction] = set()
    for obj in list(session.new) + list(session.dirty) + list(session.deleted):
        if isinstance(obj, Transaction):
            txs.add(obj)
        elif isinstance(obj, JournalLine):
            t = obj.__dict__.get("transaction")
            if t is not None:
                txs.add(t)
            elif obj.transaction_id:
                _info(session)["before"].setdefault(obj.transaction_id, ("pending", None))
    return txs


@event.listens_for(Session, "before_flush")
def _before_flush(session: Session, flush_context, instances) -> None:
    if session.info.get("history_off"):
        return
    h = _info(session)
    with session.no_autoflush:
        for tx in _touched(session):
            if tx.id is None or tx in session.new or any(tx is n for n in h["new"]):
                if tx not in h["new"]:
                    h["new"].append(tx)
                continue
            cur = h["before"].get(tx.id)
            if cur is None or cur[0] == "pending":
                h["before"][tx.id] = ("ok", _snap_db(session, tx.id), tx)
        # lines touched without their entry loaded
        for tid, v in list(h["before"].items()):
            if v[0] == "pending":
                h["before"][tid] = ("ok", _snap_db(session, tid), None)


def _accounts(db: Session, ids: set[int]) -> dict[int, Account]:
    return {a.id: a for a in db.scalars(select(Account).where(Account.id.in_(ids or {0})))} if ids else {}


def _check_closed(db: Session, before: dict | None, after: dict | None) -> None:
    """Refuse a change that modifies a closed (reconciled) period of an account."""
    snaps = [s for s in (before, after) if s]
    ids = {x["account_id"] for s in snaps for x in s["lines"]}
    accs = {i: a for i, a in _accounts(db, ids).items() if a.reconciled_until}
    if not accs:
        return

    def on(s: dict | None, aid: int) -> tuple:
        if not s:
            return ()
        return tuple(sorted((x["amount"], x["bank_entry_id"] or 0) for x in s["lines"] if x["account_id"] == aid)) + (
            s["off_statement"],)

    for aid, a in accs.items():
        dates = [dt.date.fromisoformat(s["date"]) for s in snaps if any(x["account_id"] == aid for x in s["lines"])]
        if not dates or min(dates) > a.reconciled_until:
            continue
        moved = before and after and before["date"] != after["date"]
        if before is None or after is None or moved or on(before, aid) != on(after, aid):
            raise PeriodClosed(
                f"{a.code} {a.name} est rapproché jusqu'au {a.reconciled_until:%d.%m.%Y} : rouvrez la période pour "
                f"modifier cette écriture / reconciled up to {a.reconciled_until}: reopen the period first")


def _summary(db: Session, before: dict | None, after: dict | None) -> str:
    if before is None:
        return "Créée / created"
    if after is None:
        return "Supprimée / deleted"
    parts = []
    ids = {x["account_id"] for s in (before, after) for x in s["lines"]}
    accs = _accounts(db, ids)
    name = lambda i: f"{accs[i].code} {accs[i].name}" if i in accs else str(i)  # noqa: E731
    b = {(x["account_id"], x["amount"]) for x in before["lines"]}
    a = {(x["account_id"], x["amount"]) for x in after["lines"]}
    if b != a:
        gone = sorted(b - a)
        new = sorted(a - b)
        if gone:
            parts.append("− " + ", ".join(f"{name(i)} {amt}" for i, amt in gone))
        if new:
            parts.append("+ " + ", ".join(f"{name(i)} {amt}" for i, amt in new))
    bl = {x["bank_entry_id"] for x in before["lines"] if x["bank_entry_id"]}
    al = {x["bank_entry_id"] for x in after["lines"] if x["bank_entry_id"]}
    if al - bl:
        parts.append("ligne de relevé liée / statement line linked")
    if bl - al:
        parts.append("ligne de relevé déliée / statement line unlinked")
    if before["state"] != after["state"]:
        parts.append(f"{before['state']} → {after['state']}")
    if before["date"] != after["date"]:
        parts.append(f"date {before['date']} → {after['date']}")
    if before["description"] != after["description"]:
        parts.append("libellé / description")
    if before["off_statement"] != after["off_statement"]:
        parts.append("hors relevé" if after["off_statement"] else "plus hors relevé / back on statement")
    if not parts and before["lines"] != after["lines"]:
        parts.append("notes de ligne / line memos")
    return " · ".join(parts)


@event.listens_for(Session, "before_commit")
def _before_commit(session: Session) -> None:
    if session.info.get("history_off"):
        return
    if session.new or session.dirty or session.deleted:
        session.flush()  # pending changes (e.g. a delete not flushed yet) must go through before_flush first
    h = session.info.get("history")
    if not h or not (h["before"] or h["new"]):
        return
    session.flush()
    marks = h["marks"]
    default = session.info.get("actor")
    session_note = session.info.get("actor_note")
    user_id = session.info.get("user_id")
    items: list[tuple[int, dict | None, Transaction | None]] = [(tid, v[1], v[2] if len(v) > 2 else None)
                                                               for tid, v in h["before"].items() if v[0] == "ok"]
    items += [(tx.id, None, tx) for tx in h["new"] if tx.id is not None and tx.id not in h["before"]]
    events = []
    session.info["history_off"] = True
    try:
        for tid, before, obj in items:
            after = _snap_db(session, tid)
            if _key(before) == _key(after):
                continue
            m = marks.get(id(obj)) if obj is not None else None
            actor = (m and m["actor"]) or default
            if not actor:
                raise MissingActor(f"Entry #{tid} changed without a declared actor (history.act)")
            _check_closed(session, before, after)
            if actor in AUTOMATIC and before is not None and before["state"] == "confirmed":
                raise ConfirmedEntry(f"Écriture #{tid} confirmée : un traitement automatique ({actor}) ne peut pas la modifier")
            ledger_id = (after or before)["ledger_id"]
            summary = _summary(session, before, after)
            notes = ([session_note] if session_note else []) + (m["notes"] if m else [])
            if notes:
                summary = " · ".join(notes) + (" — " + summary if summary else "")
            events.append(TransactionEvent(ledger_id=ledger_id, transaction_id=tid, actor=actor, user_id=user_id,
                                           action="created" if before is None else "deleted" if after is None else "changed",
                                           summary=summary[:2000], before=before, after=after))
        session.add_all(events)
        session.flush()
    finally:
        session.info["history_off"] = False
        session.info.pop("history", None)


@event.listens_for(Session, "after_rollback")
def _after_rollback(session: Session) -> None:
    session.info.pop("history", None)
    session.info["history_off"] = False


# ----------------------------------------------------------------------------- undo
def can_undo(db: Session, ev: TransactionEvent) -> bool:
    if (ev.after or ev.before or {}).get("source") == "opening":
        return False  # opening balances are managed on the account
    if ev.action == "created":
        cur = _snap_db(db, ev.transaction_id)
        return cur is not None and _key(cur) == _key(ev.after) and not any(x["bank_entry_id"] for x in cur["lines"])
    if ev.action == "changed":
        if _key(_snap_db(db, ev.transaction_id)) != _key(ev.after):
            return False
        # the statement lines it had must still exist and not be held by another entry now
        ids = [x["bank_entry_id"] for x in ev.before["lines"] if x["bank_entry_id"]]
        return _refs_exist(db, ev.before) and (not ids or db.scalar(select(JournalLine.id).where(
            JournalLine.bank_entry_id.in_(ids), JournalLine.transaction_id != ev.transaction_id).limit(1)) is None)
    if ev.action == "deleted":
        return _snap_db(db, ev.transaction_id) is None and _bank_lines_free(db, ev.before) and _refs_exist(db, ev.before)
    return False


def _refs_exist(db: Session, s: dict) -> bool:
    """The statement lines, invoices and accounts the snapshot points to still exist."""
    from .models import BankEntry, Invoice

    for model, key in ((BankEntry, "bank_entry_id"), (Invoice, "invoice_id"), (Account, "account_id")):
        ids = {x[key] for x in s["lines"] if x.get(key)}
        if ids and len(db.scalars(select(model.id).where(model.id.in_(ids))).all()) != len(ids):
            return False
    return True


def _bank_lines_free(db: Session, s: dict) -> bool:
    from .models import BankEntry

    ids = [x["bank_entry_id"] for x in s["lines"] if x["bank_entry_id"]]
    if not ids:
        return True
    return db.scalar(select(JournalLine.id).where(JournalLine.bank_entry_id.in_(ids)).limit(1)) is None \
        and len(db.scalars(select(BankEntry.id).where(BankEntry.id.in_(ids))).all()) == len(ids)


def _lines(s: dict):
    from .accounting import LineIn

    return [LineIn(x["account_id"], Decimal(x["amount"]), x["memo"],
                   Decimal(x["orig_amount"]) if x.get("orig_amount") else None, x.get("orig_currency"),
                   x["bank_entry_id"], x["invoice_id"], x.get("match_id")) for x in s["lines"]]


def undo(db: Session, ev: TransactionEvent) -> Transaction | None:
    """Put the entry back as it was before ``ev``. Returns the entry (None when undoing a creation)."""
    from .accounting import AccountingError, set_lines

    if not can_undo(db, ev):
        raise AccountingError("L'écriture a changé depuis : annulation impossible / the entry changed since, cannot undo")
    note = f"Annulation / undo #{ev.id}"
    if ev.action == "created":
        from .books import entries

        entries.delete(db, db.get(Transaction, ev.transaction_id), note=note)
        return None
    b = ev.before
    if ev.action == "deleted":
        tx = Transaction(id=ev.transaction_id, ledger_id=b["ledger_id"], date=dt.date.fromisoformat(b["date"]),
                         description=b["description"], source=b["source"], state=b["state"],
                         off_statement=b["off_statement"])
        db.add(tx)
        db.flush()
    else:
        tx = db.get(Transaction, ev.transaction_id)
        tx.date = dt.date.fromisoformat(b["date"])
        tx.description, tx.state, tx.off_statement = b["description"], b["state"], b["off_statement"]
    mark(db, tx, "user", note)
    freed: set[int] = set()
    if ev.action == "changed":
        # free the statement lines the entry holds now, so they can be re-attached where they were
        freed = {ln.bank_entry_id for ln in tx.lines if ln.bank_entry_id} - {x["bank_entry_id"] for x in b["lines"]}
        for ln in tx.lines:
            ln.bank_entry_id = None
        db.flush()
    invoices = {ln.invoice_id for ln in tx.lines if ln.invoice_id} | {x["invoice_id"] for x in b["lines"] if x["invoice_id"]}
    set_lines(db, tx, _lines(b), carry_links=False)
    db.flush()
    for be_id in sorted(freed):
        _rehome(db, be_id, ev)
    from .books.entries import refresh_invoices

    refresh_invoices(db, invoices)
    return tx


def _rehome(db: Session, be_id: int, cause: TransactionEvent) -> None:
    """A statement line the undone change had taken (by merging its entry away) goes back where it was:
    the merged entry is restored, or the line gets an entry of its own. It never stays unbooked."""
    from .books.statement import book_line
    from .models import BankEntry, Ledger

    db.flush()
    if db.scalar(select(JournalLine.id).where(JournalLine.bank_entry_id == be_id)) is not None:
        return
    be = db.get(BankEntry, be_id)
    if be is None:
        return
    gone = db.scalars(select(TransactionEvent).where(
        TransactionEvent.ledger_id == cause.ledger_id, TransactionEvent.action == "deleted",
        TransactionEvent.undone_by.is_(None)).order_by(TransactionEvent.id.desc())).all()
    for ev in gone:
        if any(x["bank_entry_id"] == be_id for x in (ev.before or {}).get("lines", [])) and can_undo(db, ev):
            undo(db, ev)
            ev.undone_by = cause.id
            db.flush()
            return
    book_line(db, db.get(Ledger, be.ledger_id), be, db.info.get("user_id"), allow_match=False)
    db.flush()
