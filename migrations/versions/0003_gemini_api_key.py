"""gemini api key

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("app_preference") as batch_op:
        batch_op.add_column(sa.Column("google_api_key_encrypted", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("app_preference") as batch_op:
        batch_op.drop_column("google_api_key_encrypted")
