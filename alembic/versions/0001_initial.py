"""Initial schema for Channel Analytics (PostgreSQL + SQLite compatible).

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "channels",
        sa.Column("alias", sa.String(80), primary_key=True),
        sa.Column("youtube_channel_id", sa.String(64), nullable=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("handle", sa.String(100), nullable=False, server_default=""),
        sa.Column("niche", sa.String(200), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default="active"),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="America/Sao_Paulo"),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )

    op.create_table(
        "videos",
        sa.Column("video_id", sa.String(32), primary_key=True),
        sa.Column("channel_alias", sa.String(80), sa.ForeignKey("channels.alias"), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description_len", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("thumbnail_url", sa.Text(), nullable=False, server_default=""),
        sa.Column("published_at_utc", sa.String(40), nullable=False),
        sa.Column("published_date_local", sa.String(16), nullable=False),
        sa.Column("published_hour_local", sa.Integer(), nullable=False),
        sa.Column("published_slot", sa.String(32), nullable=False),
        sa.Column("duration_sec", sa.Integer(), nullable=False),
        sa.Column("is_short", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("privacy_status", sa.String(32), nullable=False, server_default="public"),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )
    op.create_index("idx_videos_channel", "videos", ["channel_alias"])

    op.create_table(
        "channel_daily_snapshots",
        sa.Column("snapshot_date", sa.String(16), primary_key=True),
        sa.Column("channel_alias", sa.String(80), primary_key=True),
        sa.Column("source", sa.String(32), primary_key=True),
        sa.Column("window_start", sa.String(16), nullable=True),
        sa.Column("window_end", sa.String(16), nullable=True),
        sa.Column("views", sa.Integer(), nullable=True),
        sa.Column("subscribers", sa.Integer(), nullable=True),
        sa.Column("video_count", sa.Integer(), nullable=True),
        sa.Column("estimated_minutes_watched", sa.Float(), nullable=True),
        sa.Column("avg_view_duration_sec", sa.Float(), nullable=True),
        sa.Column("subscribers_gained", sa.Integer(), nullable=True),
        sa.Column("subscribers_lost", sa.Integer(), nullable=True),
        sa.Column("likes", sa.Integer(), nullable=True),
        sa.Column("comments", sa.Integer(), nullable=True),
        sa.Column("shares", sa.Integer(), nullable=True),
        sa.Column("collected_at", sa.String(40), nullable=False),
    )

    op.create_table(
        "video_data_snapshots",
        sa.Column("snapshot_date", sa.String(16), primary_key=True),
        sa.Column("video_id", sa.String(32), primary_key=True),
        sa.Column("channel_alias", sa.String(80), nullable=False),
        sa.Column("views", sa.Integer(), nullable=False),
        sa.Column("likes", sa.Integer(), nullable=False),
        sa.Column("comments", sa.Integer(), nullable=False),
        sa.Column("privacy_status", sa.String(32), nullable=False),
        sa.Column("collected_at", sa.String(40), nullable=False),
    )
    op.create_index("idx_data_snap_channel_date", "video_data_snapshots", ["channel_alias", "snapshot_date"])

    op.create_table(
        "video_analytics_snapshots",
        sa.Column("snapshot_date", sa.String(16), primary_key=True),
        sa.Column("video_id", sa.String(32), primary_key=True),
        sa.Column("channel_alias", sa.String(80), nullable=False),
        sa.Column("window_start", sa.String(16), primary_key=True),
        sa.Column("window_end", sa.String(16), primary_key=True),
        sa.Column("views", sa.Integer(), nullable=False),
        sa.Column("estimated_minutes_watched", sa.Float(), nullable=False),
        sa.Column("avg_view_duration_sec", sa.Float(), nullable=False),
        sa.Column("avg_view_percentage", sa.Float(), nullable=False),
        sa.Column("subscribers_gained", sa.Integer(), nullable=False),
        sa.Column("subscribers_lost", sa.Integer(), nullable=False),
        sa.Column("likes", sa.Integer(), nullable=False),
        sa.Column("comments", sa.Integer(), nullable=False),
        sa.Column("shares", sa.Integer(), nullable=False),
        sa.Column("impressions", sa.Integer(), nullable=True),
        sa.Column("ctr", sa.Float(), nullable=True),
        sa.Column("lag_status", sa.String(32), nullable=False),
        sa.Column("collected_at", sa.String(40), nullable=False),
    )
    op.create_index("idx_analytics_snap_channel_date", "video_analytics_snapshots", ["channel_alias", "snapshot_date"])

    op.create_table(
        "video_classifications",
        sa.Column("video_id", sa.String(32), sa.ForeignKey("videos.video_id"), primary_key=True),
        sa.Column("channel_alias", sa.String(80), nullable=False),
        sa.Column("format_label", sa.String(64), nullable=False),
        sa.Column("packaging_tag", sa.String(100), nullable=False, server_default=""),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )

    op.create_table(
        "predictions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("channel_alias", sa.String(80), nullable=False),
        sa.Column("video_id", sa.String(32), nullable=True),
        sa.Column("created_date", sa.String(16), nullable=False),
        sa.Column("metric", sa.String(64), nullable=False),
        sa.Column("target_value", sa.Float(), nullable=False),
        sa.Column("hypothesis", sa.Text(), nullable=False),
        sa.Column("rule_text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("actual_value", sa.Float(), nullable=True),
        sa.Column("outcome_note", sa.Text(), nullable=True),
        sa.Column("rule_adjustment", sa.Text(), nullable=True),
        sa.Column("evaluated_date", sa.String(16), nullable=True),
    )
    op.create_index("idx_predictions_channel", "predictions", ["channel_alias", "status"])

    op.create_table(
        "ab_tests",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("channel_alias", sa.String(80), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("dimension", sa.String(48), nullable=False),
        sa.Column("variant_a_label", sa.String(80), nullable=False),
        sa.Column("variant_a_video_id", sa.String(32), nullable=False),
        sa.Column("variant_b_label", sa.String(80), nullable=False),
        sa.Column("variant_b_video_id", sa.String(32), nullable=False),
        sa.Column("hypothesis", sa.Text(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="open"),
        sa.Column("winner", sa.String(80), nullable=True),
        sa.Column("conclusion", sa.Text(), nullable=True),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )
    op.create_index("idx_ab_tests_channel", "ab_tests", ["channel_alias"])

    op.create_table(
        "policies",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("value_json", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )

    op.create_table(
        "users",
        sa.Column("username", sa.String(64), primary_key=True),
        sa.Column("password_hash", sa.String(128), nullable=False),
        sa.Column("salt", sa.String(64), nullable=False),
        sa.Column("role", sa.String(24), nullable=False, server_default="viewer"),
        sa.Column("active", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.String(40), nullable=False),
    )

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("timestamp", sa.String(40), nullable=False),
        sa.Column("actor", sa.String(80), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("params_sanitized", sa.Text(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms", sa.Float(), nullable=False, server_default="0"),
        sa.Column("blocked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reason", sa.String(120), nullable=False, server_default=""),
    )
    op.create_index("idx_audit_log_ts", "audit_log", ["timestamp"])


def downgrade() -> None:
    op.drop_table("audit_log")
    op.drop_table("users")
    op.drop_table("policies")
    op.drop_table("ab_tests")
    op.drop_table("predictions")
    op.drop_table("video_classifications")
    op.drop_table("video_analytics_snapshots")
    op.drop_table("video_data_snapshots")
    op.drop_table("channel_daily_snapshots")
    op.drop_table("videos")
    op.drop_table("channels")
