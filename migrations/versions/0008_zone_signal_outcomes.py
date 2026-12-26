"""Add Stage 3 outcome/post-mortem columns to zone_signals plus Hermes memory & version tables."""
from alembic import op
import sqlalchemy as sa

revision = "0008_zone_signal_outcomes"
down_revision = "0007_zone_signals"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("zone_signals", sa.Column("exit_price", sa.Float(), nullable=True))
    op.add_column("zone_signals", sa.Column("closed_at", sa.DateTime(), nullable=True))
    op.add_column("zone_signals", sa.Column("r_multiple", sa.Float(), nullable=True))
    op.add_column("zone_signals", sa.Column("mfe_r", sa.Float(), nullable=True))
    op.add_column("zone_signals", sa.Column("mae_r", sa.Float(), nullable=True))
    op.add_column("zone_signals", sa.Column("post_mortem_tag", sa.String(length=32), nullable=True))
    op.add_column("zone_signals", sa.Column("post_mortem_note", sa.Text(), nullable=True))
    op.add_column(
        "zone_signals",
        sa.Column("strategy_version", sa.String(length=32), nullable=False, server_default="v1"),
    )
    op.add_column("zone_signals", sa.Column("context_snapshot_json", sa.Text(), nullable=True))

    op.create_table(
        "zone_lessons",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("zone_signal_id", sa.Integer(), sa.ForeignKey("zone_signals.id", ondelete="SET NULL"), nullable=True),
        sa.Column("strategy_version", sa.String(length=32), nullable=False, server_default="v1"),
        sa.Column("error_code", sa.String(length=64), nullable=False),
        sa.Column("lesson_text", sa.Text(), nullable=False),
        sa.Column("context_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_zone_lessons_zone_signal_id", "zone_lessons", ["zone_signal_id"])
    op.create_index("ix_zone_lessons_error_code", "zone_lessons", ["error_code"])

    op.create_table(
        "zone_strategy_versions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("version_name", sa.String(length=32), nullable=False, unique=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="CANDIDATE"),
        sa.Column("params_json", sa.Text(), nullable=False),
        sa.Column("oos_profit_factor", sa.Float(), nullable=True),
        sa.Column("oos_max_drawdown_pct", sa.Float(), nullable=True),
        sa.Column("oos_expectancy_r", sa.Float(), nullable=True),
        sa.Column("oos_trades", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("activated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_zone_strategy_versions_version_name", "zone_strategy_versions", ["version_name"])

    op.create_table(
        "zone_rejected_hypotheses",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("hypothesis_key", sa.String(length=64), nullable=False, unique=True),
        sa.Column("version_name", sa.String(length=32), nullable=True),
        sa.Column("params_json", sa.Text(), nullable=False),
        sa.Column("rejection_reason", sa.String(length=64), nullable=False),
        sa.Column("metrics_json", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_zone_rejected_hypotheses_key", "zone_rejected_hypotheses", ["hypothesis_key"])


def downgrade():
    op.drop_index("ix_zone_rejected_hypotheses_key", table_name="zone_rejected_hypotheses")
    op.drop_table("zone_rejected_hypotheses")

    op.drop_index("ix_zone_strategy_versions_version_name", table_name="zone_strategy_versions")
    op.drop_table("zone_strategy_versions")

    op.drop_index("ix_zone_lessons_error_code", table_name="zone_lessons")
    op.drop_index("ix_zone_lessons_zone_signal_id", table_name="zone_lessons")
    op.drop_table("zone_lessons")

    for col in (
        "context_snapshot_json",
        "strategy_version",
        "post_mortem_note",
        "post_mortem_tag",
        "mae_r",
        "mfe_r",
        "r_multiple",
        "closed_at",
        "exit_price",
    ):
        op.drop_column("zone_signals", col)
