"""Add optional cached gold direction; old readers/writers remain compatible."""
from alembic import op
import sqlalchemy as sa

revision = "0005_gold_expected_direction"
down_revision = "0004_provider_usage"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("gold_news_cache", sa.Column("expected_direction", sa.String(7), nullable=True))


def downgrade():
    op.drop_column("gold_news_cache", "expected_direction")
