"""Add optional actual-value provenance to economic_events; old readers/writers remain compatible."""
from alembic import op
import sqlalchemy as sa

revision = "0006_calendar_actual_source"
down_revision = "0005_gold_expected_direction"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("economic_events", sa.Column("actual_source", sa.String(20), nullable=True))
    op.add_column("economic_events", sa.Column("actual_source_title", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("economic_events", "actual_source_title")
    op.drop_column("economic_events", "actual_source")
