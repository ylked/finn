"""Quick entries: an expense (or income) from an amount and a few words, "12.50 Migros".

Paid from the ledger's default account (setting ``quick_account_id``) unless another is given, and
classified the way imports are, so that typing a category is never required:

1. the account given, if any (confirmed: the user chose it);
2. a classification rule;
3. the account this merchant's (or this text's) last entries went to (to review);
4. else the AI, the entry waiting on the suspense account meanwhile.

The app's quick form, the Siri / Shortcuts endpoint and card e-mails all go through ``add``. When the statement
arrives, the import links its line to this entry (same account and amount, close in date).
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..accounting import LineIn, get_setting, q, suspense_account
from ..models import Account, JournalLine, Ledger, Transaction
from . import entries
from .errors import NotFound

PAYMENT_TYPES = ("asset", "liability")
HISTORY = 5  # last entries of a merchant looked at to guess its account

# "12.50", "12,50", "12.-", "1'250", "12 francs 50", "CHF 12.50" (dictation writes all of these)
_CCY = r"(?:chf|francs?|balles|fr\.?)(?!\w)"
_AMOUNT = re.compile(
    rf"(?:{_CCY}\s*)?(?<![\w.,'])(\d{{1,3}}(?:'\d{{3}})+|\d+)(?:[.,](\d{{1,2}}|-))?(?![\w'])"
    rf"(?:\s*{_CCY}(?:\s+(\d{{1,2}})(?![\d.,]))?)?",
    re.IGNORECASE)
_YESTERDAY = re.compile(r"\b(hier|yesterday)\b", re.IGNORECASE)
_FILLER = re.compile(r"^(?:(?:dépense|depense|expense|spent|payé|paye|paid|de|d'|chez|à|a|au|aux|at|for|pour|on)\b\s*)+",
                     re.IGNORECASE)


class QuickError(ValueError):
    """What was sent cannot make an entry (no amount, no default account...)."""


def parse(text: str, today: dt.date | None = None) -> tuple[Decimal | None, str, dt.date]:
    """(amount, what is left as the description, date): "hier 12,50 chez Migros" -> 12.50, "Migros", yesterday."""
    today = today or dt.date.today()
    date = today
    if _YESTERDAY.search(text):
        date = today - dt.timedelta(days=1)
        text = _YESTERDAY.sub(" ", text)
    amount = None
    m = _AMOUNT.search(text)
    if m:
        whole, frac, after = m.group(1).replace("'", ""), m.group(2), m.group(3)
        cents = after if after else (frac if frac and frac != "-" else "0")
        try:
            amount = q(Decimal(f"{whole}.{cents.ljust(2, '0')}"))
        except InvalidOperation:
            amount = None
        text = text[:m.start()] + " " + text[m.end():]
    words = " ".join(text.split()).strip(" ,;:-")
    return amount, _FILLER.sub("", words).strip(" ,;:-"), date


def payment_account(db: Session, ledger: Ledger, account_id: int | None = None, code: str | None = None) -> Account:
    """The account paid from: the one given (by id or code), else the ledger's default."""
    if account_id is None and code is None:
        account_id = get_setting(ledger, "quick_account_id")
        if account_id is None:
            raise QuickError("No default payment account: choose one in Settings, or send one")
    where = Account.id == account_id if account_id is not None else Account.code == code
    acc = db.scalar(select(Account).where(Account.ledger_id == ledger.id, where))
    if acc is None or acc.is_group or not acc.is_active or acc.type not in PAYMENT_TYPES or acc.kind == "suspense":
        raise QuickError("The payment account must be an active bank, card, cash or other asset / liability account")
    return acc


def _category(db: Session, ledger: Ledger, account_id: int) -> Account:
    acc = db.get(Account, account_id)
    if acc is None or acc.ledger_id != ledger.id:
        raise NotFound("Account not found")
    if acc.is_group or not acc.is_active or acc.kind == "suspense":
        raise QuickError("Choose an active account that is not a group")
    return acc


def guess(db: Session, ledger: Ledger, text: str, *, income: bool = False) -> tuple[Account, str] | None:
    """Where this merchant's (or this exact text's) last entries went, the most frequent of the last few.
    Returns (account, merchant or text) or None."""
    from ..merchants import Matcher

    text = text.strip()
    if len(text) < 2:
        return None
    merchant = Matcher(db, ledger).by_text(text)
    same = (Transaction.merchant_id == merchant.id) if merchant is not None and merchant.id else \
        or_(func.lower(Transaction.description) == text.lower(), func.lower(Transaction.counterparty) == text.lower())
    txs = db.scalars(
        select(Transaction).options(selectinload(Transaction.lines).selectinload(JournalLine.account))
        .where(Transaction.ledger_id == ledger.id, Transaction.state != "unclassified", same)
        .order_by(Transaction.date.desc(), Transaction.id.desc()).limit(HISTORY)).all()
    wanted = "income" if income else "expense"
    seen: Counter[int] = Counter()
    accounts: dict[int, Account] = {}
    for tx in txs:
        side = [ln for ln in tx.lines if (ln.amount < 0) == income and ln.account.type not in PAYMENT_TYPES]
        if len(side) == 1 and side[0].account.type == wanted and side[0].account.is_active:
            seen[side[0].account_id] += 1
            accounts[side[0].account_id] = side[0].account
    if not seen:
        return None
    return accounts[seen.most_common(1)[0][0]], merchant.name if merchant is not None else text


def add(db: Session, ledger: Ledger, *, text: str, amount: Decimal | None = None, date: dt.date | None = None,
        account_id: int | None = None, account_code: str | None = None, category_id: int | None = None,
        income: bool = False, user_id: int | None = None, actor: str = "user") -> tuple[Transaction, str]:
    """A new entry from a quick input. Returns it and how it was classified:
    ``chosen``, ``rule``, ``history`` or ``ai`` (waiting on the suspense account)."""
    parsed, words, when = parse(text)
    if amount is None:
        amount = parsed
    else:  # the amount came apart: numbers in the text belong to the description
        words = " ".join(text.split())
    if amount is None or q(amount) <= 0:
        raise QuickError("No amount: write it with the text (\"12.50 Migros\") or send it")
    amount = q(amount)
    if not words:
        raise QuickError("Say what it was (\"12.50 Migros\")")
    pay = payment_account(db, ledger, account_id, account_code)
    sign = -1 if income else 1
    counter = _category(db, ledger, category_id) if category_id is not None else suspense_account(db, ledger.id)
    tx = entries.create(db, ledger, date=date or when, description=words[:500], user_id=user_id,
                        lines=[LineIn(pay.id, -sign * amount), LineIn(counter.id, sign * amount)])
    if category_id is not None:
        return tx, "chosen"
    return tx, classify(db, ledger, tx, words, income=income, actor=actor)


def classify(db: Session, ledger: Ledger, tx: Transaction, words: str, *, income: bool, actor: str) -> str:
    """Classify a new entry waiting on suspense: ``rule``, ``history`` or ``ai`` (queued)."""
    from ..ai.classify import apply_rules

    if apply_rules(db, tx):
        return "rule"
    found = guess(db, ledger, words, income=income)
    if found is not None:
        acc, name = found
        entries.classify(db, tx, acc, state="auto", reason=f"Comme les dernières fois / as last time: {name}",
                         confidence=None, actor=actor)
        return "history"
    tx.ai_status = "pending" if get_setting(ledger, "auto_classify", True) else "none"
    return "ai"


def sides(tx: Transaction) -> tuple[JournalLine, JournalLine]:
    """(the payment line, the other line) of a quick entry."""
    pay = next(ln for ln in tx.lines if ln.account.type in PAYMENT_TYPES and ln.account.kind != "suspense")
    return pay, next(ln for ln in tx.lines if ln is not pay)


def recent(db: Session, ledger: Ledger, limit: int = 8) -> list[dict]:
    """The last different things entered by hand, to enter again in one tap: text, category, account."""
    txs = db.scalars(
        select(Transaction).options(selectinload(Transaction.lines).selectinload(JournalLine.account))
        .where(Transaction.ledger_id == ledger.id, Transaction.source == "manual", Transaction.state != "unclassified")
        .order_by(Transaction.date.desc(), Transaction.id.desc()).limit(100)).all()
    out: list[dict] = []
    seen: set[tuple[str, int]] = set()
    for tx in txs:
        if len(tx.lines) != 2:
            continue
        pay = next((ln for ln in tx.lines if ln.account.type in PAYMENT_TYPES), None)
        other = next((ln for ln in tx.lines if ln is not pay), None)
        if pay is None or other is None or other.account.type not in ("expense", "income") or not other.account.is_active:
            continue
        key = (tx.description.lower(), other.account_id)
        if key in seen:
            continue
        seen.add(key)
        out.append({"text": tx.description, "category_id": other.account_id, "category": other.account.name,
                    "account_id": pay.account_id, "income": other.account.type == "income",
                    "amount": abs(other.amount)})
        if len(out) >= limit:
            break
    return out
