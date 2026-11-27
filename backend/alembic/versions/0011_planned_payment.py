"""planned payment of a bill: an e-banking order noted, not executed yet

- invoices.planned_date / planned_account_id: when and from which account the bill will be paid.
  Nothing is booked; the import recognises the payment by it.

Revision ID: 0011
Revises: 0010
"""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("invoices", sa.Column("planned_date", sa.Date(), nullable=True))
    op.add_column("invoices", sa.Column("planned_account_id", sa.Integer(),
                                        sa.ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True))
    # a plan names its date and account (deleting the account drops the plan); bills to pay only
    op.create_check_constraint("ck_invoice_plan", "invoices",
                               "(planned_date IS NULL OR direction = 'in') AND (planned_account_id IS NULL OR planned_date IS NOT NULL)")


def downgrade() -> None:
    op.drop_constraint("ck_invoice_plan", "invoices")
    op.drop_column("invoices", "planned_account_id")
    op.drop_column("invoices", "planned_date")
