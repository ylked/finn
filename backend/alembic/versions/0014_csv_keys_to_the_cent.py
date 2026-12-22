"""CSV duplicate keys read the amount to the cent and ignore padding

The key of a CSV row hashed its amount as the file wrote it, so one purchase exported as "19.5" and later
as "19.50" had two keys and was imported twice; and the spaces of its text counted (the pattern meant to
collapse them never matched). The importer now uses the amount to the cent and single spaces; this
recomputes the keys already stored the same way, from what each line keeps (date, amount, description or
reference, and its rank among the identical rows of its file), so old and new imports recognise each other.

A key another line of the account already holds (a purchase imported twice before this fix) is left as
it was: the unique key stays unique, and that duplicate is for the user to remove.

Revision ID: 0014
Revises: 0013
"""
import hashlib

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    db = op.get_bind()
    rows = db.execute(sa.text(
        "SELECT be.id, be.account_id, be.batch_id, be.booking_date, be.amount, be.description, be.bank_ref, be.dedup_key "
        "FROM bank_entries be JOIN import_batches b ON b.id = be.batch_id WHERE b.kind = 'csv' ORDER BY be.id")).all()
    taken: dict[int, set[str]] = {}
    for r in rows:
        taken.setdefault(r.account_id, set()).add(r.dedup_key)
    seen: dict[tuple[int, str], int] = {}
    for r in rows:
        # as csv_import.parse_report builds it (the amount is stored to the cent)
        base = r.bank_ref or f"{r.booking_date}|{r.amount:.2f}|{' '.join((r.description or '').lower().split())}"
        seen[(r.batch_id, base)] = n = seen.get((r.batch_id, base), 0) + 1
        key = "csv:" + hashlib.sha256(f"{base}#{n}".encode()).hexdigest()[:40]
        if key == r.dedup_key or key in taken[r.account_id]:
            continue
        taken[r.account_id].discard(r.dedup_key)
        taken[r.account_id].add(key)
        db.execute(sa.text("UPDATE bank_entries SET dedup_key = :k WHERE id = :id"), {"k": key, "id": r.id})


def downgrade() -> None:
    pass  # the old keys cannot be rebuilt (they hashed the amount as each file wrote it); new ones work for both
