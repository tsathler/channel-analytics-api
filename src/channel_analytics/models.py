"""Modelos SQLAlchemy 2.x (compatíveis com PostgreSQL e SQLite)."""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Channel(Base):
    __tablename__ = "channels"

    alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    youtube_channel_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    handle: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    niche: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="America/Sao_Paulo")
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Video(Base):
    __tablename__ = "videos"
    __table_args__ = (Index("idx_videos_channel", "channel_alias"),)

    video_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), ForeignKey("channels.alias"), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description_len: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    thumbnail_url: Mapped[str] = mapped_column(Text, nullable=False, default="")
    published_at_utc: Mapped[str] = mapped_column(String(40), nullable=False)
    published_date_local: Mapped[str] = mapped_column(String(16), nullable=False)
    published_hour_local: Mapped[int] = mapped_column(Integer, nullable=False)
    published_slot: Mapped[str] = mapped_column(String(32), nullable=False)
    duration_sec: Mapped[int] = mapped_column(Integer, nullable=False)
    is_short: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    privacy_status: Mapped[str] = mapped_column(String(32), nullable=False, default="public")
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class ChannelDailySnapshot(Base):
    __tablename__ = "channel_daily_snapshots"

    snapshot_date: Mapped[str] = mapped_column(String(16), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    window_start: Mapped[str | None] = mapped_column(String(16), nullable=True)
    window_end: Mapped[str | None] = mapped_column(String(16), nullable=True)
    views: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subscribers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    video_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimated_minutes_watched: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_view_duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    subscribers_gained: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subscribers_lost: Mapped[int | None] = mapped_column(Integer, nullable=True)
    likes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    comments: Mapped[int | None] = mapped_column(Integer, nullable=True)
    shares: Mapped[int | None] = mapped_column(Integer, nullable=True)
    collected_at: Mapped[str] = mapped_column(String(40), nullable=False)


class VideoDataSnapshot(Base):
    __tablename__ = "video_data_snapshots"
    __table_args__ = (Index("idx_data_snap_channel_date", "channel_alias", "snapshot_date"),)

    snapshot_date: Mapped[str] = mapped_column(String(16), primary_key=True)
    video_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), nullable=False)
    views: Mapped[int] = mapped_column(Integer, nullable=False)
    likes: Mapped[int] = mapped_column(Integer, nullable=False)
    comments: Mapped[int] = mapped_column(Integer, nullable=False)
    privacy_status: Mapped[str] = mapped_column(String(32), nullable=False)
    collected_at: Mapped[str] = mapped_column(String(40), nullable=False)


class VideoAnalyticsSnapshot(Base):
    __tablename__ = "video_analytics_snapshots"
    __table_args__ = (Index("idx_analytics_snap_channel_date", "channel_alias", "snapshot_date"),)

    snapshot_date: Mapped[str] = mapped_column(String(16), primary_key=True)
    video_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), nullable=False)
    window_start: Mapped[str] = mapped_column(String(16), primary_key=True)
    window_end: Mapped[str] = mapped_column(String(16), primary_key=True)
    views: Mapped[int] = mapped_column(Integer, nullable=False)
    estimated_minutes_watched: Mapped[float] = mapped_column(Float, nullable=False)
    avg_view_duration_sec: Mapped[float] = mapped_column(Float, nullable=False)
    avg_view_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    subscribers_gained: Mapped[int] = mapped_column(Integer, nullable=False)
    subscribers_lost: Mapped[int] = mapped_column(Integer, nullable=False)
    likes: Mapped[int] = mapped_column(Integer, nullable=False)
    comments: Mapped[int] = mapped_column(Integer, nullable=False)
    shares: Mapped[int] = mapped_column(Integer, nullable=False)
    impressions: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    lag_status: Mapped[str] = mapped_column(String(32), nullable=False)
    collected_at: Mapped[str] = mapped_column(String(40), nullable=False)


class VideoClassification(Base):
    __tablename__ = "video_classifications"

    video_id: Mapped[str] = mapped_column(String(32), ForeignKey("videos.video_id"), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), nullable=False)
    format_label: Mapped[str] = mapped_column(String(64), nullable=False)
    packaging_tag: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Prediction(Base):
    __tablename__ = "predictions"
    __table_args__ = (Index("idx_predictions_channel", "channel_alias", "status"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel_alias: Mapped[str] = mapped_column(String(80), nullable=False)
    video_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_date: Mapped[str] = mapped_column(String(16), nullable=False)
    metric: Mapped[str] = mapped_column(String(64), nullable=False)
    target_value: Mapped[float] = mapped_column(Float, nullable=False)
    hypothesis: Mapped[str] = mapped_column(Text, nullable=False)
    rule_text: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    actual_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    outcome_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    rule_adjustment: Mapped[str | None] = mapped_column(Text, nullable=True)
    evaluated_date: Mapped[str | None] = mapped_column(String(16), nullable=True)


class ABTest(Base):
    __tablename__ = "ab_tests"
    __table_args__ = (Index("idx_ab_tests_channel", "channel_alias"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    channel_alias: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    dimension: Mapped[str] = mapped_column(String(48), nullable=False)
    variant_a_label: Mapped[str] = mapped_column(String(80), nullable=False)
    variant_a_video_id: Mapped[str] = mapped_column(String(32), nullable=False)
    variant_b_label: Mapped[str] = mapped_column(String(80), nullable=False)
    variant_b_video_id: Mapped[str] = mapped_column(String(32), nullable=False)
    hypothesis: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    winner: Mapped[str | None] = mapped_column(String(80), nullable=True)
    conclusion: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class Policy(Base):
    __tablename__ = "policies"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)


class User(Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(64), primary_key=True)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    salt: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="viewer")
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (Index("idx_audit_log_ts", "timestamp"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    timestamp: Mapped[str] = mapped_column(String(40), nullable=False)
    actor: Mapped[str] = mapped_column(String(80), nullable=False)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    params_sanitized: Mapped[str] = mapped_column(Text, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    blocked: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reason: Mapped[str] = mapped_column(String(120), nullable=False, default="")


class VideoReachDaily(Base):
    """Impressões e CTR diários vindos da YouTube Reporting API (`channel_reach_basic_a1`)."""

    __tablename__ = "video_reach_daily"
    __table_args__ = (Index("idx_reach_channel_date", "channel_alias", "report_date"),)

    report_date: Mapped[str] = mapped_column(String(16), primary_key=True)
    channel_alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    video_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    impressions: Mapped[int] = mapped_column(Integer, nullable=False)
    ctr: Mapped[float] = mapped_column(Float, nullable=False)
    source_report_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    collected_at: Mapped[str] = mapped_column(String(40), nullable=False)


class ReportingJob(Base):
    """Jobs registrados na YouTube Reporting API por canal."""

    __tablename__ = "reporting_jobs"

    channel_alias: Mapped[str] = mapped_column(String(80), primary_key=True)
    report_type_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    job_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_48h")
    created_at: Mapped[str] = mapped_column(String(40), nullable=False)
    last_report_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    updated_at: Mapped[str] = mapped_column(String(40), nullable=False)
