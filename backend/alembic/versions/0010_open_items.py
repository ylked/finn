"""open items: matched lines on people's and suppliers' accounts; invoices sent to clients

- journal_lines.match_id: lines of one receivable / payable account that settle each other;
  the database keeps a match on a single such account, and never on an invoice line;
- invoices.direction (in: a bill to pay, out: an invoice sent) and party_account_id (the client's account).

Revision ID: 0010
Revises: 0009
"""
import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("journal_lines", sa.Column("match_id", sa.BigInteger(), nullable=True))
    op.create_index("ix_journal_lines_match_id", "journal_lines", ["match_id"])
    op.create_check_constraint("ck_line_invoice_or_match", "journal_lines", "invoice_id IS NULL OR match_id IS NULL")
    op.execute("CREATE SEQUENCE journal_match_seq")
    op.execute("""
CREATE FUNCTION finn_match_one_account() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE n integer; k integer;
BEGIN
    IF NEW.match_id IS NULL OR NOT EXISTS (SELECT 1 FROM journal_lines WHERE id = NEW.id) THEN
        RETURN NULL;
    END IF;
    SELECT count(DISTINCT account_id) INTO n FROM journal_lines WHERE match_id = NEW.match_id;
    SELECT count(*) INTO k FROM accounts WHERE id = NEW.account_id AND kind IN ('receivable', 'payable');
    IF n > 1 OR k = 0 THEN
        RAISE EXCEPTION 'match % spans several accounts or is not on a receivable / payable account', NEW.match_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_match_one_account AFTER INSERT OR UPDATE ON journal_lines
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finn_match_one_account();
""")
    op.add_column("invoices", sa.Column("direction", sa.String(3), nullable=False, server_default="in"))
    op.add_column("invoices", sa.Column("party_account_id", sa.Integer(),
                                        sa.ForeignKey("accounts.id", ondelete="RESTRICT"), nullable=True))
    op.create_check_constraint("ck_invoice_direction", "invoices", "direction in ('in','out')")
    op.create_check_constraint("ck_invoice_out_party", "invoices", "direction = 'in' OR party_account_id IS NOT NULL")
    op.create_index("uq_invoice_out_number", "invoices", ["ledger_id", "number"], unique=True,
                    postgresql_where=sa.text("direction = 'out'"))


def downgrade() -> None:
    op.drop_index("uq_invoice_out_number", "invoices")
    op.drop_constraint("ck_invoice_out_party", "invoices")
    op.drop_constraint("ck_invoice_direction", "invoices")
    op.drop_column("invoices", "party_account_id")
    op.drop_column("invoices", "direction")
    op.execute("DROP TRIGGER IF EXISTS trg_match_one_account ON journal_lines")
    op.execute("DROP FUNCTION IF EXISTS finn_match_one_account()")
    op.execute("DROP SEQUENCE IF EXISTS journal_match_seq")
    op.drop_constraint("ck_line_invoice_or_match", "journal_lines")
    op.drop_index("ix_journal_lines_match_id", "journal_lines")
    op.drop_column("journal_lines", "match_id")
