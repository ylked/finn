"""statement lines: dates may be corrected by a re-read

A CSV import read with a wrong date column (the purchase date taken as the booking date) is read again
from its raw rows with the corrected profile (``books.statement.reread``). The account and amount of an
imported line stay unchangeable; its dates may change only in a transaction that declares a re-read
(``SET LOCAL finn.reread = 'on'``), which checks that every line keeps its amount and text.

Revision ID: 0016
Revises: 0015
"""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE OR REPLACE FUNCTION finn_statement_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.account_id <> OLD.account_id OR NEW.amount <> OLD.amount
       OR ((NEW.booking_date <> OLD.booking_date OR NEW.value_date IS DISTINCT FROM OLD.value_date)
           AND coalesce(current_setting('finn.reread', true), '') <> 'on') THEN
        RAISE EXCEPTION 'statement line % cannot be changed once imported', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
""")


def downgrade() -> None:
    op.execute("""
CREATE OR REPLACE FUNCTION finn_statement_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.account_id <> OLD.account_id OR NEW.amount <> OLD.amount OR NEW.booking_date <> OLD.booking_date
       OR NEW.value_date IS DISTINCT FROM OLD.value_date THEN
        RAISE EXCEPTION 'statement line % cannot be changed once imported', OLD.id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;
""")
