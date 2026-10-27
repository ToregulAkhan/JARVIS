"""Shared cross-process request counter for rate-limited external providers."""
from alembic import op
import sqlalchemy as sa

revision = "0004_provider_usage"
down_revision = "0003_archive_context"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "provider_usage",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("date", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("date", "provider", name="uq_provider_usage_date_provider"),
    )


def downgrade():
    op.drop_table("provider_usage")
