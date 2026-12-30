"""Bank feeds: transactions read online (app/integrations) entered before their statement arrives.

A feed never replaces a statement. What it brings and no statement has yet becomes a provisional entry
(source ``feed``), classified like a quick entry; when the statement is imported, the line takes that entry
over (``take_over``), which is from then on an ordinary imported one. Where statements already reach, they
are right: nothing is entered.

The service lists its transactions again each time, without ids. They are told apart by counting: of n
equal transactions (same day, amount and currency) listed, those beyond the ones already stored are new.
A ``FeedItem`` is kept for each, so an entry the user deletes does not come back.

A feed is for one account: a connection should give one only (Settings warns otherwise).
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import vault
from ..accounting import LineIn, get_setting, q, suspense_account
from ..checks import last_statement_date
from ..history import mark
from ..integrations import INTEGRATIONS, IntegrationError, RemoteConnection, RemoteTransaction
from ..matching import find_line_match, similarity, tokens
from ..models import Account, BankEntry, Feed, FeedItem, JournalLine, Ledger, Transaction
from . import entries, quick


@dataclass
class Fetched:
    connection: RemoteConnection
    transactions: list[RemoteTransaction]


def fetch(feed: Feed) -> Fetched:
    """Ask the service (network only: nothing is read from or written to the books)."""
    service = INTEGRATIONS.get(feed.kind)
    if service is None:
        raise IntegrationError(f"Unknown integration: {feed.kind}")
    secret = vault.unseal(feed.secret)
    connection = next((c for c in service.connections(secret) if c.id == feed.remote_id), None)
    if connection is None:
        raise IntegrationError(f"{service.name} : cette connexion n’existe plus / this connection no longer exists")
    return Fetched(connection, service.transactions(secret, feed.remote_id))


def describe(feed: Feed, c: RemoteConnection) -> None:
    feed.remote_name = c.name[:200]
    feed.remote_accounts = [{"iban": a.iban, "name": a.name} for a in c.accounts]
    feed.as_of = c.as_of


# ----------------------------------------------------------------------------- new transactions
def store(db: Session, feed: Feed, got: Fetched) -> int:
    """Enter what is new. Returns the number of entries created."""
    describe(feed, got.connection)
    ledger, account = db.get(Ledger, feed.ledger_id), db.get(Account, feed.account_id)
    groups: dict[tuple, list[str]] = defaultdict(list)
    for t in got.transactions:
        if t.amount:
            groups[(t.date, q(t.amount), t.currency)].append(t.label[:500])
    created = 0
    if groups:
        stored: dict[tuple, list[FeedItem]] = defaultdict(list)
        for it in db.scalars(select(FeedItem).where(FeedItem.feed_id == feed.id,
                                                    FeedItem.date >= min(k[0] for k in groups))):
            stored[(it.date, it.amount, it.currency)].append(it)
        last = last_statement_date(db, account)
        for key in sorted(groups):
            for label in _new_labels(groups[key], stored[key]):
                item = FeedItem(feed_id=feed.id, date=key[0], amount=key[1], currency=key[2], label=label)
                _enter(db, ledger, account, feed, item, last)
                db.add(item)
                db.flush()
                created += item.status == "booked"
    if created:
        from ..ai.receipts import rematch_unmatched

        rematch_unmatched(db, ledger.id)
    return created


def _new_labels(listed: list[str], stored: list[FeedItem]) -> list[str]:
    """The labels listed beyond the stored items. One whose label the service reworded is not a new one."""
    left = list(listed)
    reworded = 0
    for it in stored:
        if it.label in left:
            left.remove(it.label)
        else:
            reworded += 1
    return left[reworded:]


def _enter(db: Session, ledger: Ledger, account: Account, feed: Feed, item: FeedItem, last: dt.date | None) -> None:
    """Decide what a new transaction is: known from a statement, already typed, to skip, or an entry to make."""
    line = _statement_line(db, feed, item)
    if line is not None:
        item.status, item.transaction_id = "statement", line.transaction_id
        return
    if item.currency != account.currency:
        item.status, item.note = "skipped", "currency"
    elif account.reconciled_until and item.date <= account.reconciled_until:
        item.status, item.note = "skipped", "closed"
    elif last is not None and item.date < last:  # (its last day may be incomplete in a file downloaded that day)
        item.status, item.note = "skipped", "not_on_statement"
    elif last is None and item.date < feed.start_date:
        item.status, item.note = "skipped", "before_start"
    if item.status == "skipped":
        return
    known = None
    if get_setting(ledger, "auto_match", True):
        known = find_line_match(db, ledger.id, account.id, item.amount, item.date, item.label,
                                int(get_setting(ledger, "match_tolerance_days", 7)), exclude=_claimed(db, ledger),
                                until=item.date + dt.timedelta(days=1))  # typed on the day paid, booked then or later
    if known is not None:
        item.status, item.transaction_id = "linked", known.transaction_id
        return
    item.status, item.transaction_id = "booked", _book(db, ledger, account, feed, item).id


def _claimed(db: Session, ledger: Ledger) -> set[int]:
    """Entries that already stand for a transaction of a feed: two equal coffees stay two."""
    return set(db.scalars(select(FeedItem.transaction_id).join(Feed)
                          .where(Feed.ledger_id == ledger.id, FeedItem.transaction_id.is_not(None))))


def _statement_line(db: Session, feed: Feed, item: FeedItem) -> JournalLine | None:
    """What the statements already booked for this transaction, unless it stands for another one."""
    lines = db.scalars(
        select(JournalLine).join(BankEntry, BankEntry.id == JournalLine.bank_entry_id)
        .where(BankEntry.account_id == feed.account_id,
               BankEntry.amount == item.amount, BankEntry.booking_date == item.date,
               JournalLine.transaction_id.not_in(
                   select(FeedItem.transaction_id).where(FeedItem.feed_id == feed.id, FeedItem.date == item.date,
                                                         FeedItem.amount == item.amount,
                                                         FeedItem.transaction_id.is_not(None))))
        .order_by(JournalLine.id)).all()
    words = tokens(item.label)
    return max(lines, key=lambda ln: similarity(words, tokens(ln.bank_entry.description, ln.bank_entry.counterparty)),
               default=None)


def _book(db: Session, ledger: Ledger, account: Account, feed: Feed, item: FeedItem) -> Transaction:
    from .invoices import link_payment, match_entry

    text = item.label or INTEGRATIONS[feed.kind].name
    tx = entries.create(db, ledger, date=item.date, description=text, source="feed", user_id=feed.created_by,
                        lines=[LineIn(account.id, item.amount), LineIn(suspense_account(db, ledger.id).id, -item.amount)])
    mark(db, tx, "import", INTEGRATIONS[feed.kind].name)
    inv = match_entry(db, ledger, tx, _line_on(tx, account.id)) if get_setting(ledger, "auto_match", True) else None
    if inv is not None:
        link_payment(db, ledger, inv, tx)
    else:
        quick.classify(db, ledger, tx, text, income=item.amount > 0, actor="import")
    return tx


def _line_on(tx: Transaction, account_id: int) -> JournalLine:
    return next(ln for ln in tx.lines if ln.account_id == account_id)


# ----------------------------------------------------------------------------- the statement arrives
def provisional_line(db: Session, be: BankEntry) -> JournalLine | None:
    """The entry a feed made, or found already typed, for this statement line: same account, day and amount,
    then the closest text."""
    lines = db.execute(
        select(JournalLine, FeedItem.label).join(Transaction, Transaction.id == JournalLine.transaction_id)
        .join(FeedItem, FeedItem.transaction_id == Transaction.id)
        .where(JournalLine.account_id == be.account_id, JournalLine.amount == be.amount,
               JournalLine.bank_entry_id.is_(None), FeedItem.date == be.booking_date, FeedItem.amount == be.amount)
        .order_by(JournalLine.id)).all()
    words = tokens(be.description, be.counterparty)
    best = max(lines, key=lambda x: similarity(words, tokens(x[1])), default=None)
    return best[0] if best is not None else None


def take_over(db: Session, ledger: Ledger, tx: Transaction, be: BankEntry) -> None:
    """The statement line ``be`` now backs the provisional ``tx``: it becomes an imported entry, with the
    statement's date and fuller text (a text the user wrote stays), and keeps its classification."""
    from ..ai.classify import apply_rules
    from .invoices import link_payment, match_entry
    from .statement import entry_date

    label = db.scalar(select(FeedItem.label).where(FeedItem.transaction_id == tx.id).order_by(FeedItem.id).limit(1))
    tx.source = "bank" if be.batch.kind == "camt053" else "csv"
    tx.date = entry_date(ledger, be)
    if label is None or tx.description == (label or tx.description):
        tx.description = be.description[:500] or tx.description
    tx.counterparty = tx.counterparty or be.counterparty
    db.flush()
    db.refresh(tx, ["lines"])
    if tx.state == "confirmed" or any(ln.invoice_id for ln in tx.lines):
        return
    if get_setting(ledger, "auto_match", True):
        inv = match_entry(db, ledger, tx, _line_on(tx, be.account_id), be)  # the reference is only on the statement
        if inv is not None:
            link_payment(db, ledger, inv, tx)
            return
    if tx.state == "unclassified":
        if apply_rules(db, tx):
            tx.ai_status = "done"
        elif get_setting(ledger, "auto_classify", True):
            tx.ai_status, tx.ai_attempts = "pending", 0  # there is more to read than before

