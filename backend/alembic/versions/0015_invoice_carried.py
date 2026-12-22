"""invoices: status 'carried'

The bill of a debt (a credit card) that a newer bill of the same debt replaces: what it left unpaid
moved into that one ("amount of the last bill"), so there is nothing left to pay on it.

Revision ID: 0015
Revises: 0014
"""
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_invoice_status", "invoices", type_="check")
    op.create_check_constraint("ck_invoice_status", "invoices", "status in ('draft','open','paid','carried')")


def downgrade() -> None:
    op.execute("UPDATE invoices SET status = 'open' WHERE status = 'carried'")
    op.drop_constraint("ck_invoice_status", "invoices", type_="check")
    op.create_check_constraint("ck_invoice_status", "invoices", "status in ('draft','open','paid')")
