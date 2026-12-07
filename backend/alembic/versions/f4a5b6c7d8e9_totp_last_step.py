"""a two-factor code lets someone in once

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
Create Date: 2026-12-05

A code from an authenticator was accepted any number of times within its 30
seconds, so one seen over a shoulder or caught in transit could be used again
straight away (RFC 6238 section 5.2). The step of the last code accepted is kept
on the account, and a code is accepted only for a later step. Empty until the
account's next code; emptied with every new secret.
"""

from alembic import op
import sqlalchemy as sa


revision = "f4a5b6c7d8e9"
down_revision = "e3f4a5b6c7d8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("totp_last_step", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("users", "totp_last_step")
