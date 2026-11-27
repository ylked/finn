"""contacts: the people (and organisations) behind the receivable accounts

- contacts: one per person's account (its name stays the account's): kind person / organisation,
  address, e-mail, phone, IBAN, language, and the token of the page shared with them;
- invoices.sent_at: when the invoice was last e-mailed.

Every existing person's account (receivable, not a group) gets its contact, as a person.

Revision ID: 0012
Revises: 0011
"""
import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ledger_id", sa.Integer(), sa.ForeignKey("ledgers.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("account_id", sa.Integer(), sa.ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("kind", sa.String(12), nullable=False, server_default="person"),
        sa.Column("street", sa.String(70)), sa.Column("building", sa.String(16)),
        sa.Column("postcode", sa.String(16)), sa.Column("town", sa.String(35)),
        sa.Column("country", sa.String(2), nullable=False, server_default="CH"),
        sa.Column("email", sa.String(255)), sa.Column("phone", sa.String(40)), sa.Column("iban", sa.String(34)),
        sa.Column("locale", sa.String(8)), sa.Column("notes", sa.Text()),
        sa.Column("share_token", sa.String(64), unique=True),
        sa.Column("shared_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind in ('person','organisation')", name="ck_contact_kind"),
    )
    op.add_column("invoices", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.execute("""
        INSERT INTO contacts (ledger_id, account_id, kind)
        SELECT ledger_id, id, 'person' FROM accounts WHERE kind = 'receivable' AND NOT is_group""")


def downgrade() -> None:
    op.drop_column("invoices", "sent_at")
    op.drop_table("contacts")
