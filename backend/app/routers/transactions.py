import datetime as dt
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session, object_session, selectinload

from ..accounting import LineIn
from ..ai.classify import apply_rules_to_unclassified
from ..auth import Ctx, ctx, writer
from ..books import entries, statement
from ..books.errors import NotFound
from ..db import get_db
from ..merchants import brief
from ..models import Account, BankEntry, ClassificationRule, ImportBatch, JournalLine, Transaction
from ..schemas import (
    BankEntryOut,
    InvoiceBrief,
    LineOut,
    ReceiptBrief,
    RuleIn,
    RuleOut,
    TransactionDetail,
    TransactionIn,
    TransactionOut,
    TransactionPage,
)
from ..worker import worker

router = APIRouter(prefix="/api", tags=["transactions"])


def _load(db: Session, c: Ctx, tx_id: int, lock: bool = False) -> Transaction:
    return entries.load(db, c.ledger.id, tx_id, lock=lock)


def statement_accounts(db: Session, ledger_id: int) -> set[int]:
    """Accounts that receive imported statements (cached for the request's session)."""
    key = ("statement_accounts", ledger_id)
    if key not in db.info:
        db.info[key] = set(db.scalars(select(ImportBatch.account_id).where(ImportBatch.ledger_id == ledger_id).distinct()))
    return db.info[key]


def to_out(tx: Transaction, cls=TransactionOut):
    lines = [
        LineOut(
            id=ln.id,
            account_id=ln.account_id,
            account_code=ln.account.code,
            account_name=ln.account.name,
            account_kind=ln.account.kind,
            account_type=ln.account.type,
            amount=ln.amount,
            memo=ln.memo,
            orig_amount=ln.orig_amount,
            orig_currency=ln.orig_currency,
            bank_entry_id=ln.bank_entry_id,
            invoice_id=ln.invoice_id,
        )
        for ln in tx.lines
    ]
    inv_line = next((ln for ln in tx.lines if ln.invoice_id), None)
    invoice = None
    if inv_line is not None and inv_line.invoice is not None:
        i = inv_line.invoice
        from ..books.invoices import party_name

        invoice = InvoiceBrief(id=i.id, issuer=party_name(i), number=i.number, status=i.status, due_date=i.due_date,
                               amount=i.amount, role="booking" if i.transaction_id == tx.id else "payment",
                               direction=i.direction)
    # lines that a bank statement should confirm: on accounts that get imported statements (not cash, Uber credit…)
    with_stmt = statement_accounts(object_session(tx), tx.ledger_id)
    pay = [ln for ln in tx.lines if ln.account_id in with_stmt]
    data = dict(
        id=tx.id,
        date=tx.date,
        description=tx.description,
        counterparty=tx.counterparty,
        notes=tx.notes,
        source=tx.source,
        state=tx.state,
        ai_status=tx.ai_status,
        ai_confidence=tx.ai_confidence,
        ai_reason=tx.ai_reason,
        lines=lines,
        receipts=[ReceiptBrief.model_validate(r) for r in tx.receipts],
        reconcilable=bool(pay),
        reconciled=bool(pay) and (tx.off_statement or all(ln.bank_entry_id for ln in pay)),
        merchant=brief(tx.merchant),
        merchant_locked=tx.merchant_locked,
        stats_hidden=tx.stats_hidden,
        off_statement=tx.off_statement,
        invoice=invoice,
        created_at=tx.created_at,
        updated_at=tx.updated_at,
    )
    if cls is TransactionDetail:
        data["bank_entries"] = [BankEntryOut.model_validate(ln.bank_entry) for ln in tx.lines if ln.bank_entry]
    return cls(**data)


@router.get("/transactions", response_model=TransactionPage)
def list_transactions(
    account_id: int | None = None,
    state: list[str] = Query(default=[]),
    source: str | None = None,
    q: str | None = None,
    date_from: dt.date | None = None,
    date_to: dt.date | None = None,
    unreconciled: bool = False,
    amount: Decimal | None = None,
    merchant_id: int | None = None,
    stats_hidden: bool | None = None,
    limit: int = Query(50, le=500),
    offset: int = 0,
    c: Ctx = Depends(ctx),
    db: Session = Depends(get_db),
):
    stmt = select(Transaction).where(Transaction.ledger_id == c.ledger.id)
    if account_id:
        ids = [account_id] + _descendants(db, c.ledger.id, account_id)
        stmt = stmt.where(
            exists().where(JournalLine.transaction_id == Transaction.id, JournalLine.account_id.in_(ids))
        )
    if state:
        stmt = stmt.where(Transaction.state.in_(state))
    if merchant_id:
        stmt = stmt.where(Transaction.merchant_id == merchant_id)
    if stats_hidden is not None:
        stmt = stmt.where(Transaction.stats_hidden.is_(stats_hidden))
    if source:
        # "imported" = from a statement (camt or CSV); several origins may be given comma-separated
        wanted = {x for part in source.split(",") for x in (("bank", "csv") if part == "imported" else (part,))}
        stmt = stmt.where(Transaction.source.in_(wanted))
    if date_from:
        stmt = stmt.where(Transaction.date >= date_from)
    if date_to:
        stmt = stmt.where(Transaction.date <= date_to)
    if amount is not None:
        stmt = stmt.where(
            exists().where(JournalLine.transaction_id == Transaction.id, func.abs(JournalLine.amount) == abs(amount))
        )
    if q:
        # accent-insensitive: "electro" finds "Électronique"
        like = func.unaccent(f"%{q}%")
        stmt = stmt.where(
            or_(*(func.unaccent(col).ilike(like) for col in (Transaction.description, Transaction.counterparty, Transaction.notes)))
        )
    if unreconciled:
        stmt = stmt.where(
            exists()
            .where(JournalLine.transaction_id == Transaction.id, JournalLine.bank_entry_id.is_(None))
            .where(JournalLine.account_id.in_(select(ImportBatch.account_id)))
            .where(Transaction.off_statement.is_(False))
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.options(
            selectinload(Transaction.lines).selectinload(JournalLine.account), selectinload(Transaction.receipts),
            selectinload(Transaction.merchant),
        )
        .order_by(Transaction.date.desc(), Transaction.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return TransactionPage(items=[to_out(t) for t in rows], total=total)


def _descendants(db: Session, ledger_id: int, account_id: int) -> list[int]:
    accounts = db.execute(select(Account.id, Account.parent_id).where(Account.ledger_id == ledger_id)).all()
    children: dict[int, list[int]] = {}
    for aid, pid in accounts:
        if pid:
            children.setdefault(pid, []).append(aid)
    out, stack = [], [account_id]
    while stack:
        for ch in children.get(stack.pop(), []):
            out.append(ch)
            stack.append(ch)
    return out


@router.post("/transactions/apply-rules")
def apply_rules_now(c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    n = apply_rules_to_unclassified(db, c.ledger.id)
    db.commit()
    return {"classified": n}


@router.get("/transactions/stats")
def stats(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Transaction.state, func.count()).where(Transaction.ledger_id == c.ledger.id).group_by(Transaction.state)
    ).all()
    pending_ai = db.scalar(
        select(func.count()).where(Transaction.ledger_id == c.ledger.id, Transaction.ai_status == "pending")
    )
    return {"by_state": dict(rows), "ai_pending": pending_ai}


@router.get("/transactions/{tx_id}", response_model=TransactionDetail)
def get_transaction(tx_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return to_out(_load(db, c, tx_id), TransactionDetail)


def _lines(body: TransactionIn) -> list[LineIn]:
    return [
        LineIn(ln.account_id, ln.amount, ln.memo, ln.orig_amount, ln.orig_currency, ln.bank_entry_id)
        for ln in body.lines
    ]


@router.post("/transactions", response_model=TransactionDetail)
def create(body: TransactionIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    tx = entries.create(db, c.ledger, date=body.date, description=body.description, lines=_lines(body),
                        counterparty=body.counterparty, notes=body.notes, user_id=c.user.id)
    db.commit()
    return to_out(_load(db, c, tx.id), TransactionDetail)


@router.put("/transactions/{tx_id}", response_model=TransactionDetail)
def update(tx_id: int, body: TransactionIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    tx = _load(db, c, tx_id, lock=True)
    entries.edit(db, c.ledger, tx, date=body.date, description=body.description, counterparty=body.counterparty,
                 notes=body.notes, lines=_lines(body), confirm=body.confirm)
    db.commit()
    return to_out(_load(db, c, tx.id), TransactionDetail)


@router.post("/transactions/confirm")
def confirm_many(ids: list[int], c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    n = entries.confirm_many(db, c.ledger.id, ids)
    db.commit()
    return {"confirmed": n}


class BulkAccountIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    account_id: int
    # None: set the counter side (everything except the bank/card side), single-line counter sides only.
    # Given: replace this account by account_id on every line that uses it (works inside splits too).
    from_account_id: int | None = None
    confirm: bool = True


@router.post("/transactions/bulk-account")
def bulk_account(body: BulkAccountIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Move many entries to another account at once. Statement-backed lines are never changed."""
    out = entries.bulk_account(db, c.ledger, body.ids, body.account_id, body.from_account_id, body.confirm)
    db.commit()
    return out


class StatsHiddenIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=1000)
    hidden: bool = True


class OffStatementIn(BaseModel):
    value: bool


@router.put("/transactions/{tx_id}/off-statement", response_model=TransactionDetail)
def off_statement(tx_id: int, body: OffStatementIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Confirm an entry will not appear on any statement (or undo): book checks stop reporting it."""
    entries.set_off_statement(db, _load(db, c, tx_id), body.value)
    db.commit()
    return to_out(_load(db, c, tx_id), TransactionDetail)


@router.post("/transactions/stats-hidden")
def set_stats_hidden(body: StatsHiddenIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Hide entries from the insights lists (largest expenses, merchants); totals keep counting them."""
    txs = db.scalars(select(Transaction).where(Transaction.ledger_id == c.ledger.id, Transaction.id.in_(body.ids)))
    n = 0
    for tx in txs:
        tx.stats_hidden = body.hidden
        n += 1
    db.commit()
    return {"updated": n}


@router.post("/transactions/{tx_id}/reclassify", response_model=TransactionDetail)
def reclassify(tx_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Put the counter side back on suspense and queue the AI again."""
    tx = entries.reclassify(db, c.ledger, _load(db, c, tx_id, lock=True))
    db.commit()
    worker.wake()
    return to_out(_load(db, c, tx.id), TransactionDetail)


@router.delete("/transactions/{tx_id}")
def delete(tx_id: int, keep: int | None = None, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Delete an entry. ``keep``: the entry it duplicates, which receives its documents and notes."""
    tx = _load(db, c, tx_id, lock=True)
    if keep:
        entries.absorb(db, tx, _load(db, c, keep), why=f"doublon / duplicate of #{keep}")
    else:
        entries.delete(db, tx)
    db.commit()
    return {"ok": True}


@router.post("/transactions/{tx_id}/lines/{line_id}/unlink", response_model=TransactionDetail)
def unlink(tx_id: int, line_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Undo a wrong automatic match: the statement entry gets its own new transaction."""
    tx = _load(db, c, tx_id, lock=True)
    ln = next((x for x in tx.lines if x.id == line_id), None)
    if ln is None or ln.bank_entry_id is None:
        raise HTTPException(404, "Line is not linked to a statement entry")
    new_tx = statement.unlink(db, c.ledger, db.get(BankEntry, ln.bank_entry_id))
    db.commit()
    worker.wake()
    return to_out(_load(db, c, new_tx.id), TransactionDetail)


@router.post("/transactions/{tx_id}/rule", response_model=RuleOut)
def rule_from_tx(tx_id: int, body: RuleIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    _load(db, c, tx_id)
    return create_rule(body, c, db)


# ---------------------------------------------------------------- unbooked statement entries
@router.get("/bank-entries/unbooked", response_model=list[BankEntryOut])
def unbooked(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return db.scalars(
        select(BankEntry)
        .outerjoin(JournalLine, JournalLine.bank_entry_id == BankEntry.id)
        .where(BankEntry.ledger_id == c.ledger.id, JournalLine.id.is_(None))
        .order_by(BankEntry.booking_date)
    ).all()


def _entry(db: Session, c: Ctx, entry_id: int) -> BankEntry:
    be = db.get(BankEntry, entry_id)
    if be is None or be.ledger_id != c.ledger.id:
        raise NotFound("Entry not found")
    return be


@router.post("/bank-entries/{entry_id}/book", response_model=TransactionDetail)
def book(entry_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    _, tx = statement.book_line(db, c.ledger, _entry(db, c, entry_id), c.user.id)
    db.commit()
    worker.wake()
    return to_out(_load(db, c, tx.id), TransactionDetail)


@router.post("/bank-entries/{entry_id}/link/{line_id}", response_model=TransactionDetail)
def link_entry(entry_id: int, line_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    """Manually reconcile a statement entry with an existing unreconciled line. When the statement
    entry already has its own entry (the other half of a transfer imported separately), that duplicate
    is merged in: documents and merchant move over, then it is deleted."""
    ln = db.get(JournalLine, line_id)
    if ln is None or ln.ledger_id != c.ledger.id:
        raise NotFound("Not found")
    tx = statement.link(db, c.ledger, _entry(db, c, entry_id), ln)
    db.commit()
    return to_out(_load(db, c, tx.id), TransactionDetail)


@router.get("/transactions/{tx_id}/match-candidates")
def match_candidates(tx_id: int, c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    """Statement entries that could back a line of this transaction not linked to a statement yet:
    same account and amount, within 30 days. Entries still sitting in their own imported entry are
    included (``merge_with``): linking merges that duplicate in."""
    tx = _load(db, c, tx_id)
    out = []
    if tx.source == "opening":
        return out  # an opening balance is not a statement movement
    for ln in tx.lines:
        if ln.bank_entry_id or ln.account.kind == "suspense":
            continue
        entries = db.scalars(
            select(BankEntry)
            .where(
                BankEntry.account_id == ln.account_id,
                BankEntry.amount == ln.amount,
                BankEntry.booking_date.between(tx.date - dt.timedelta(days=30), tx.date + dt.timedelta(days=30)),
            )
            .order_by(func.abs(BankEntry.booking_date - tx.date))
            .limit(10)
        ).all()
        items = []
        for e in entries:
            other = e.line.transaction if e.line is not None else None
            if other is not None and (other.id == tx.id or not statement.standalone(other)):
                continue
            item = BankEntryOut.model_validate(e).model_dump(mode="json")
            item["merge_with"] = (
                {"id": other.id, "description": other.description, "date": other.date.isoformat()} if other else None
            )
            items.append(item)
        if items:
            out.append({"line_id": ln.id, "account_code": ln.account.code, "account_name": ln.account.name,
                        "entries": items})
    return out


# ---------------------------------------------------------------- rules
@router.get("/rules", response_model=list[RuleOut])
def list_rules(c: Ctx = Depends(ctx), db: Session = Depends(get_db)):
    return db.scalars(
        select(ClassificationRule)
        .where(ClassificationRule.ledger_id == c.ledger.id)
        .order_by(ClassificationRule.priority, ClassificationRule.id)
    ).all()


@router.post("/rules", response_model=RuleOut)
def create_rule(body: RuleIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    target = db.get(Account, body.target_account_id)
    if target is None or target.ledger_id != c.ledger.id or target.is_group:
        raise HTTPException(422, "Invalid target account")
    if body.direction not in ("any", "in", "out"):
        raise HTTPException(422, "Invalid direction")
    r = ClassificationRule(ledger_id=c.ledger.id, **body.model_dump())
    db.add(r)
    db.flush()
    apply_rules_to_unclassified(db, c.ledger.id)
    db.commit()
    return r


@router.put("/rules/{rule_id}", response_model=RuleOut)
def update_rule(rule_id: int, body: RuleIn, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    r = db.get(ClassificationRule, rule_id)
    if r is None or r.ledger_id != c.ledger.id:
        raise HTTPException(404, "Rule not found")
    for k, v in body.model_dump().items():
        setattr(r, k, v)
    db.commit()
    return r


@router.delete("/rules/{rule_id}")
def delete_rule(rule_id: int, c: Ctx = Depends(writer), db: Session = Depends(get_db)):
    r = db.get(ClassificationRule, rule_id)
    if r is None or r.ledger_id != c.ledger.id:
        raise HTTPException(404, "Rule not found")
    db.delete(r)
    db.commit()
    return {"ok": True}
