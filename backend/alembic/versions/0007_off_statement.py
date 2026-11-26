"""entries confirmed as not expected on any statement (book checks ignore them)

Revision ID: 0007
Revises: 0006
"""
import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("off_statement", sa.Boolean(), nullable=False, server_default="false"))


def downgrade() -> None:
    op.drop_column("transactions", "off_statement")
