"""Add video_reach_daily and reporting_jobs tables for YouTube Reporting API.

Revision ID: 0002_video_reach_daily
Revises: 0001_initial
Create Date: 2026-12-26
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0002_video_reach_daily"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "video_reach_daily",
        sa.Column("report_date", sa.String(16), primary_key=True),
        sa.Column("channel_alias", sa.String(80), primary_key=True),
        sa.Column("video_id", sa.String(32), primary_key=True),
        sa.Column("impressions", sa.Integer(), nullable=False),
        sa.Column("ctr", sa.Float(), nullable=False),
        sa.Column("source_report_id", sa.String(128), nullable=False, server_default=""),
        sa.Column("collected_at", sa.String(40), nullable=False),
    )
    op.create_index("idx_reach_channel_date", "video_reach_daily", ["channel_alias", "report_date"])

    op.create_table(
        "reporting_jobs",
        sa.Column("channel_alias", sa.String(80), primary_key=True),
        sa.Column("report_type_id", sa.String(64), primary_key=True),
        sa.Column("job_id", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_48h"),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("last_report_at", sa.String(40), nullable=True),
        sa.Column("updated_at", sa.String(40), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("reporting_jobs")
    op.drop_index("idx_reach_channel_date", table_name="video_reach_daily")
    op.drop_table("video_reach_daily")
