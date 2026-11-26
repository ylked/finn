"""rules of the books enforced by the database

- every entry has at least two lines summing to zero (checked at commit: deferred);
- a line linked to a statement line is on its account, for its amount (checked at commit);
- statement lines are immutable once imported (account, amount, dates).

Revision ID: 0009
Revises: 0008
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE FUNCTION finn_check_balanced(tid integer) RETURNS void LANGUAGE plpgsql AS $$
DECLARE n integer; s numeric;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM transactions WHERE id = tid) THEN
        RETURN;  -- the entry was deleted (its lines go with it)
    END IF;
    SELECT count(*), coalesce(sum(amount), 0) INTO n, s FROM journal_lines WHERE transaction_id = tid;
    IF n < 2 OR s <> 0 THEN
        RAISE EXCEPTION 'entry #% is not balanced: % line(s), sum %', tid, n, s USING ERRCODE = 'check_violation';
    END IF;
END $$;

CREATE FUNCTION finn_lines_balanced() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        PERFORM finn_check_balanced(NEW.transaction_id);
    END IF;
    IF TG_OP IN ('UPDATE', 'DELETE') AND (TG_OP = 'DELETE' OR OLD.transaction_id <> NEW.transaction_id) THEN
        PERFORM finn_check_balanced(OLD.transaction_id);
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_lines_balanced AFTER INSERT OR UPDATE OR DELETE ON journal_lines
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finn_lines_balanced();

CREATE FUNCTION finn_entry_has_lines() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM finn_check_balanced(NEW.id);
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_entry_has_lines AFTER INSERT ON transactions
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finn_entry_has_lines();

CREATE FUNCTION finn_statement_link() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE be record;
BEGIN
    IF NEW.bank_entry_id IS NULL OR NOT EXISTS (SELECT 1 FROM journal_lines WHERE id = NEW.id) THEN
        RETURN NULL;
    END IF;
    SELECT account_id, amount INTO be FROM bank_entries WHERE id = NEW.bank_entry_id;
    IF be.account_id <> NEW.account_id OR be.amount <> NEW.amount THEN
        RAISE EXCEPTION 'line % is linked to statement line % of another account or amount', NEW.id, NEW.bank_entry_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_statement_link AFTER INSERT OR UPDATE ON journal_lines
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION finn_statement_link();

CREATE FUNCTION finn_statement_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.account_id <> OLD.account_id OR NEW.amount <> OLD.amount OR NEW.booking_date <> OLD.booking_date
       OR NEW.value_date IS DISTINCT FROM OLD.value_date THEN
        RAISE EXCEPTION 'statement line % cannot be changed once imported', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_statement_immutable BEFORE UPDATE ON bank_entries
    FOR EACH ROW EXECUTE FUNCTION finn_statement_immutable();
""")


def downgrade() -> None:
    op.execute("""
DROP TRIGGER IF EXISTS trg_statement_immutable ON bank_entries;
DROP TRIGGER IF EXISTS trg_statement_link ON journal_lines;
DROP TRIGGER IF EXISTS trg_entry_has_lines ON transactions;
DROP TRIGGER IF EXISTS trg_lines_balanced ON journal_lines;
DROP FUNCTION IF EXISTS finn_statement_immutable();
DROP FUNCTION IF EXISTS finn_statement_link();
DROP FUNCTION IF EXISTS finn_entry_has_lines();
DROP FUNCTION IF EXISTS finn_lines_balanced();
DROP FUNCTION IF EXISTS finn_check_balanced(integer);
""")
