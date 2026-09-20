"""Keep statistical context when raw news text expires."""
from alembic import op
import sqlalchemy as sa

revision = "0003_archive_context"
down_revision = "0002_repair_history"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("news", sa.Column("archived_at", sa.DateTime(), nullable=True))


def downgrade():
    op.drop_column("news", "archived_at")
