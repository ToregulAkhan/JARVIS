"""Add zone_signals table for XAUUSD Zone-to-Zone Trend signal scanner and dedup."""
from alembic import op
import sqlalchemy as sa

revision = "0007_zone_signals"
down_revision = "0006_calendar_actual_source"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "zone_signals",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("asset", sa.String(length=32), nullable=False, server_default="XAUUSD"),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("trigger_mode", sa.String(length=16), nullable=False),
        sa.Column("trigger_type", sa.String(length=16), nullable=False),
        sa.Column("bar_timestamp", sa.DateTime(), nullable=False),
        sa.Column("direction", sa.String(length=8), nullable=False),
        sa.Column("entry_price", sa.Float(), nullable=False),
        sa.Column("stop_loss", sa.Float(), nullable=False),
        sa.Column("take_profit", sa.Float(), nullable=False),
        sa.Column("rr", sa.Float(), nullable=False),
        sa.Column("atr", sa.Float(), nullable=True),
        sa.Column("lot_size", sa.Float(), nullable=True),
        sa.Column("risk_usd", sa.Float(), nullable=True),
        sa.Column("entry_zone_low", sa.Float(), nullable=True),
        sa.Column("entry_zone_high", sa.Float(), nullable=True),
        sa.Column("target_zone_low", sa.Float(), nullable=True),
        sa.Column("target_zone_high", sa.Float(), nullable=True),
        sa.Column("zone_touch_number", sa.Integer(), nullable=True),
        sa.Column("htf_bias", sa.String(length=16), nullable=True),
        sa.Column("premium_discount_pct", sa.Float(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("news_status", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="OPEN"),
        sa.Column("sent_to_telegram", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("trade_id", sa.Integer(), sa.ForeignKey("trades.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint(
            "asset", "mode", "trigger_mode", "bar_timestamp",
            name="uq_zone_signals_dedup",
        ),
    )
    op.create_index("ix_zone_signals_asset", "zone_signals", ["asset"])
    op.create_index("ix_zone_signals_bar_timestamp", "zone_signals", ["bar_timestamp"])


def downgrade():
    op.drop_index("ix_zone_signals_bar_timestamp", table_name="zone_signals")
    op.drop_index("ix_zone_signals_asset", table_name="zone_signals")
    op.drop_table("zone_signals")
