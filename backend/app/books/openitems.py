"""Open items: what people owe me and what I owe, item by item, and what settled each one.

Accounts of kind ``receivable`` (people, clients) and ``payable`` (bills to pay) hold open items.
Every line on such an account is one of:

- an invoice line (``invoice_id``): the invoice's booking or one of its payments. The invoice is the
  item; its payments settle it (books/invoices.py);
- a loose line: something owed (the share of a purchase someone owes me, an expense to be invoiced) or
  something that pays (their transfer). Lines that settle each other share a ``match_id``. A match
  that adds up to zero is closed; otherwise what is left is still open (a partial payment).

Matching never changes an amount or an account; the database keeps a match on one such account
(migration 0010) and never on an invoice line. Matches survive edits of the entries (set_lines keeps
them on a line left on its account) and are recorded in their entries' history.
"""

from __future__ import annotations

import datetime as dt
import itertools
from decimal import Decimal

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, selectinload

from ..history import mark
from ..models import Account, Invoice, JournalLine, Ledger, Transaction
from .errors import Conflict, NotFound

KINDS = ("receivable", "payable")
ZERO = Decimal(0)
SUGGEST_DAYS = 120  # a payment is looked for among items this close in date
SUGGEST_MAX_ITEMS = 4  # one payment settling up to this many items


def natural(acc: Account) -> int:
    """+1 when a positive amount means 'owed to me' on this account (assets), -1 otherwise."""
    return 1 if acc.type in ("asset", "expense") else -1


def accounts(db: Session, ledger_id: int) -> list[Account]:
    return list(db.scalars(select(Account).where(
        Account.ledger_id == ledger_id, Account.kind.in_(KINDS), Account.is_group.is_(False)).order_by(Account.code)))


def _account(db: Session, ledger_id: int, account_id: int) -> Account:
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != ledger_id:
        raise NotFound("Account not found")
    if acc.kind not in KINDS or acc.is_group:
        raise Conflict("Open items are kept on people's and suppliers' accounts (receivable / payable)")
    return acc


def _lines(db: Session, acc: Account) -> list[JournalLine]:
    return list(db.scalars(
        select(JournalLine)
        .options(selectinload(JournalLine.transaction))
        .join(Transaction)
        .where(JournalLine.account_id == acc.id)
        .order_by(Transaction.date, Transaction.id, JournalLine.id)
    ))


# ----------------------------------------------------------------------------- matching
def match(db: Session, ledger: Ledger, line_ids: list[int], *, actor: str | None = None) -> int:
    """These lines settle each other. Lines already matched bring their match along (the matches merge).
    Returns the match id."""
    lines = list(db.scalars(select(JournalLine).options(selectinload(JournalLine.transaction))
                            .where(JournalLine.id.in_(set(line_ids) or {0}))))
    if len(lines) != len(set(line_ids)) or any(ln.ledger_id != ledger.id for ln in lines):
        raise NotFound("Line not found")
    olds = {ln.match_id for ln in lines if ln.match_id}
    if olds:  # a real match joins whole; what is left of an undone one (one side only) does not
        old = list(db.scalars(select(JournalLine).options(selectinload(JournalLine.transaction))
                              .where(JournalLine.match_id.in_(olds))))
        for mid in olds:
            group = [ln for ln in old if ln.match_id == mid]
            if any(ln.amount > 0 for ln in group) and any(ln.amount < 0 for ln in group):
                lines += [ln for ln in group if ln not in lines]
    if len({ln.account_id for ln in lines}) != 1:
        raise Conflict("Only lines of the same account can settle each other")
    _account(db, ledger.id, lines[0].account_id)
    if any(ln.invoice_id for ln in lines):
        raise Conflict("An invoice line is settled through its invoice: link the payment to the invoice")
    if len(lines) < 2 or not (any(ln.amount > 0 for ln in lines) and any(ln.amount < 0 for ln in lines)):
        raise Conflict("A match needs what is owed and what pays it (amounts of both signs)")
    mid = db.scalar(text("SELECT nextval('journal_match_seq')"))
    others = lambda ln: ", ".join(f"#{x.transaction_id}" for x in lines if x.transaction_id != ln.transaction_id)  # noqa: E731
    for ln in lines:
        mark(db, ln.transaction, actor, f"Rapprochée avec / matched with {others(ln)}")
        ln.match_id = mid
    db.flush()
    return mid


def unmatch(db: Session, ledger: Ledger, match_id: int, *, actor: str | None = None) -> None:
    lines = list(db.scalars(select(JournalLine).options(selectinload(JournalLine.transaction))
                            .where(JournalLine.match_id == match_id, JournalLine.ledger_id == ledger.id)))
    if not lines:
        raise NotFound("Match not found")
    for ln in lines:
        mark(db, ln.transaction, actor, "Rapprochement annulé / match undone")
        ln.match_id = None
    db.flush()


def settled_lines(db: Session, line_ids: list[int]) -> list[int]:
    """Those of the lines that are in a real match (one holding both what is owed and what paid it)."""
    real = select(JournalLine.match_id).where(JournalLine.match_id.is_not(None)).group_by(JournalLine.match_id) \
        .having(func.min(JournalLine.amount) < 0, func.max(JournalLine.amount) > 0)
    return list(db.scalars(select(JournalLine.id).where(JournalLine.id.in_(line_ids or [0]),
                                                        JournalLine.match_id.in_(real))))


# ----------------------------------------------------------------------------- views
def _line(ln: JournalLine, sign: int) -> dict:
    tx = ln.transaction
    return {"line_id": ln.id, "transaction_id": tx.id, "date": tx.date, "description": tx.description,
            "counterparty": tx.counterparty, "memo": ln.memo, "amount": sign * ln.amount, "source": tx.source,
            "state": tx.state}


def items(db: Session, ledger: Ledger, account_id: int, today: dt.date | None = None) -> dict:
    """One account: open and settled items, invoices included, and matches worth proposing.
    Amounts in the account's natural sign: on a person's account, + they owe me, - I owe them."""
    from . import invoices as inv_svc

    acc = _account(db, ledger.id, account_id)
    today = today or dt.date.today()
    sign = natural(acc)
    lines = _lines(db, acc)
    loose = [ln for ln in lines if not ln.invoice_id]
    groups: dict[int, list[JournalLine]] = {}
    for ln in loose:
        if ln.match_id:
            groups.setdefault(ln.match_id, []).append(ln)
    # a match is real while it holds what is owed and what paid it (one side undone: its lines are open again)
    real = {mid for mid, ls in groups.items() if any(x.amount > 0 for x in ls) and any(x.amount < 0 for x in ls)}
    unmatched = [ln for ln in loose if ln.match_id not in real]
    matches = []
    for mid, ls in groups.items():
        if mid not in real:
            continue
        left = sign * sum((ln.amount for ln in ls), ZERO)
        matches.append({"match_id": mid, "open": left, "closed": left == 0,
                        "date": max(ln.transaction.date for ln in ls), "lines": [_line(ln, sign) for ln in ls]})
    matches.sort(key=lambda m: m["date"], reverse=True)

    inv_ids = {ln.invoice_id for ln in lines if ln.invoice_id}
    invs = list(db.scalars(select(Invoice).where(Invoice.id.in_(inv_ids or {0}))))
    rems = inv_svc.remaining_many(db, invs)
    invoices = []
    for inv in invs:
        own = [ln for ln in lines if ln.invoice_id == inv.id]
        invoices.append({
            "invoice_id": inv.id, "direction": inv.direction, "number": inv.number, "status": inv.status,
            "name": inv_svc.party_name(inv), "issue_date": inv.issue_date, "due_date": inv.due_date,
            "amount": inv.amount, "open": rems.get(inv.id, ZERO) if inv.status != "draft" else ZERO,
            "overdue": inv.status == "open" and inv.due_date is not None and inv.due_date < today,
            "lines": [_line(ln, sign) for ln in own],
        })
    invoices.sort(key=lambda i: (i["status"] == "paid", i["issue_date"] or dt.date.min))

    open_lines = [_line(ln, sign) for ln in unmatched]
    balance = sign * sum((ln.amount for ln in lines), ZERO)
    return {
        "account": {"id": acc.id, "code": acc.code, "name": acc.name, "kind": acc.kind, "type": acc.type},
        "balance": balance,
        "open": open_lines,
        "partial": [m for m in matches if not m["closed"]],
        "settled": [m for m in matches if m["closed"]],
        "invoices": invoices,
        "suggestions": suggestions(unmatched, sign),
    }


def suggestions(unmatched: list[JournalLine], sign: int) -> list[dict]:
    """Matches to propose: a payment equal to one item, or to the sum of a few items close in date,
    when exactly one combination fits. Each line is proposed once."""
    used: set[int] = set()
    out = []
    pays = sorted(unmatched, key=lambda ln: (-abs(ln.amount), ln.transaction.date))
    for p in pays:
        if p.id in used:
            continue
        opp = [ln for ln in unmatched if ln.id not in used and ln.id != p.id and (ln.amount > 0) != (p.amount > 0)
               and abs((ln.transaction.date - p.transaction.date).days) <= SUGGEST_DAYS]
        opp.sort(key=lambda ln: abs((ln.transaction.date - p.transaction.date).days))
        opp = opp[:12]
        found = None
        for k in range(1, SUGGEST_MAX_ITEMS + 1):
            fits = [c for c in itertools.combinations(opp, k) if sum((x.amount for x in c), ZERO) == -p.amount]
            if len(fits) == 1:
                found = fits[0]
                break
            if fits:  # ambiguous: let the person choose
                break
        if found:
            used.update([p.id, *(x.id for x in found)])
            out.append({"line_ids": [p.id, *(x.id for x in found)], "amount": sign * p.amount,
                        "lines": [_line(x, sign) for x in (p, *found)]})
    return out


def overview(db: Session, ledger: Ledger, today: dt.date | None = None) -> dict:
    """Every person and supplier account with a balance or open items: what is owed each way."""
    today = today or dt.date.today()
    accs = accounts(db, ledger.id)
    bal = dict(db.execute(select(JournalLine.account_id, func.sum(JournalLine.amount))
                          .where(JournalLine.account_id.in_([a.id for a in accs] or [0]))
                          .group_by(JournalLine.account_id)).all())
    # loose lines not settled yet (no match, or a match left with one side only)
    real = select(JournalLine.match_id).where(JournalLine.match_id.is_not(None)).group_by(JournalLine.match_id) \
        .having(func.min(JournalLine.amount) < 0, func.max(JournalLine.amount) > 0)
    counts = dict(db.execute(
        select(JournalLine.account_id, func.count())
        .where(JournalLine.account_id.in_([a.id for a in accs] or [0]), JournalLine.invoice_id.is_(None),
               (JournalLine.match_id.is_(None)) | (JournalLine.match_id.not_in(real)))
        .group_by(JournalLine.account_id)).all())
    rows, owed_to_me, i_owe = [], ZERO, ZERO
    for a in accs:
        b = natural(a) * Decimal(bal.get(a.id) or 0)
        n = counts.get(a.id, 0)
        if b == 0 and n == 0:
            continue
        # a positive balance on an asset account is owed to me; on a liability, by me
        mine = b if a.type == "asset" else -b
        if mine > 0:
            owed_to_me += mine
        else:
            i_owe -= mine
        rows.append({"account_id": a.id, "code": a.code, "name": a.name, "kind": a.kind, "type": a.type,
                     "balance": b, "owed_to_me": mine, "open_lines": n})
    rows.sort(key=lambda r: -abs(r["owed_to_me"]))
    return {"accounts": rows, "owed_to_me": owed_to_me, "i_owe": i_owe}
