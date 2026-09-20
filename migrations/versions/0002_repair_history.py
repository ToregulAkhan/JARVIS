"""Repair cash-only close dates and invalidate prices with no historical provenance."""
from alembic import op
import sqlalchemy as sa

revision = "0002_repair_history"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade():
    # Legacy trades have no modified_at: prefer opened_at; if even that is absent,
    # migration time is the only available fallback (not the true closing time).
    op.execute(sa.text("UPDATE trades SET closed_at = COALESCE(opened_at, CURRENT_TIMESTAMP) WHERE status = 'CLOSED' AND closed_at IS NULL"))
    op.execute(sa.text("DELETE FROM gold_news_cache WHERE translated_title IS NULL"))
    # Old jobs wrote today's price to all horizons; do not retain false accuracy.
    op.execute(sa.text("""UPDATE outcomes SET price_at_signal = NULL, price_after_1h = NULL,
        price_after_4h = NULL, price_after_24h = NULL, checked_at = NULL,
        was_correct = NULL, evaluation_status = 'insufficient_data'
        WHERE price_observations IS NULL"""))


def downgrade():
    # Fabricated historical quotes and unknown close times cannot be reconstructed.
    pass
