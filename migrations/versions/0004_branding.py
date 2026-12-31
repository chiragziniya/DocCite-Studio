"""branding

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("app_preference") as batch_op:
        batch_op.add_column(sa.Column("app_name", sa.String(length=80), nullable=True))
        batch_op.add_column(sa.Column("logo_type", sa.String(length=8), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("app_preference") as batch_op:
        batch_op.drop_column("logo_type")
        batch_op.drop_column("app_name")
