"""feeds: bank transactions read online between two statements (app/integrations, books/feeds.py)

Revision ID: 0018
Revises: 0017
"""
import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    now = sa.func.now()
    op.create_table(
        "feeds",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ledger_id", sa.Integer(), sa.ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("secret", sa.Text(), nullable=False),
        sa.Column("remote_id", sa.String(200), nullable=False),
        sa.Column("remote_name", sa.String(200), nullable=False),
        sa.Column("remote_accounts", sa.JSON(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("every_hours", sa.Integer(), nullable=False, server_default="12"),
        sa.Column("next_sync_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("as_of", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text()),
        sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.UniqueConstraint("ledger_id", "kind", "remote_id", name="uq_feed_remote"),
        sa.CheckConstraint("every_hours in (12, 24)", name="ck_feed_every_hours"),
    )
    op.create_index("ix_feeds_ledger_id", "feeds", ["ledger_id"])
    op.create_table(
        "feed_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("feed_id", sa.Integer(), sa.ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("label", sa.String(500), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("note", sa.String(32)),
        sa.Column("transaction_id", sa.Integer(), sa.ForeignKey("transactions.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.CheckConstraint("status in ('booked','linked','statement','skipped')", name="ck_feed_item_status"),
    )
    op.create_index("ix_feed_items_feed_date", "feed_items", ["feed_id", "date"])
    op.create_index("ix_feed_items_transaction_id", "feed_items", ["transaction_id"])
    op.drop_constraint("ck_tx_source", "transactions", type_="check")
    op.create_check_constraint("ck_tx_source", "transactions",
                               "source in ('bank','csv','feed','manual','receipt','opening','invoice')")


def downgrade() -> None:
    op.execute("UPDATE transactions SET source = 'manual' WHERE source = 'feed'")
    op.drop_constraint("ck_tx_source", "transactions", type_="check")
    op.create_check_constraint("ck_tx_source", "transactions",
                               "source in ('bank','csv','manual','receipt','opening','invoice')")
    op.drop_table("feed_items")
    op.drop_table("feeds")
