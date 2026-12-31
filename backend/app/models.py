"""SQLAlchemy ORM models for HLBK Creator Engine."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class StreamSession(Base):
    """Represents a live stream, Twitch VOD, or uploaded gameplay recording."""

    __tablename__ = "stream_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    external_id: Mapped[Optional[str]] = mapped_column(String(128), unique=True, nullable=True)
    title: Mapped[str] = mapped_column(String(256))
    game_title: Mapped[str] = mapped_column(String(128), default="Unknown Game")
    source_type: Mapped[str] = mapped_column(String(32), default="local")  # local | twitch_vod | rtmp_live
    source_path: Mapped[str] = mapped_column(String(512))
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    fps: Mapped[float] = mapped_column(Float, default=60.0)
    resolution: Mapped[str] = mapped_column(String(32), default="1920x1080")
    status: Mapped[str] = mapped_column(String(32), default="ingested")  # live | ingested | analyzing | analyzed | failed
    bitrate_kbps: Mapped[int] = mapped_column(Integer, default=0)
    dropped_frames_pct: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    highlights: Mapped[list["Highlight"]] = relationship(back_populates="stream", cascade="all, delete-orphan")


class Highlight(Base):
    """Detected gameplay highlight window with multi-signal breakdown."""

    __tablename__ = "highlights"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    stream_id: Mapped[int] = mapped_column(ForeignKey("stream_sessions.id", ondelete="CASCADE"), index=True)
    start_sec: Mapped[float] = mapped_column(Float)
    end_sec: Mapped[float] = mapped_column(Float)
    peak_sec: Mapped[float] = mapped_column(Float)
    score: Mapped[float] = mapped_column(Float, index=True)
    visual_score: Mapped[float] = mapped_column(Float, default=0.0)
    audio_score: Mapped[float] = mapped_column(Float, default=0.0)
    ocr_score: Mapped[float] = mapped_column(Float, default=0.0)
    event_label: Mapped[str] = mapped_column(String(128), default="High-Intensity Moment")
    ocr_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="detected")  # detected | rendered | dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    stream: Mapped["StreamSession"] = relationship(back_populates="highlights")
    clips: Mapped[list["GeneratedClip"]] = relationship(back_populates="highlight", cascade="all, delete-orphan")


class GeneratedClip(Base):
    """Rendered 9:16 Short or 16:9 compilation ready for approval/publishing."""

    __tablename__ = "generated_clips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    highlight_id: Mapped[Optional[int]] = mapped_column(ForeignKey("highlights.id", ondelete="SET NULL"), nullable=True)
    stream_id: Mapped[int] = mapped_column(ForeignKey("stream_sessions.id", ondelete="CASCADE"), index=True)
    format_type: Mapped[str] = mapped_column(String(32), default="short_9_16")  # short_9_16 | compilation_16_9
    duration_sec: Mapped[float] = mapped_column(Float, default=0.0)
    file_path: Mapped[str] = mapped_column(String(512))
    thumbnail_path: Mapped[str] = mapped_column(String(512), default="")
    content_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(Text)
    hashtags: Mapped[str] = mapped_column(String(512), default="#gaming #shorts #twitch")
    pinned_comment: Mapped[str] = mapped_column(Text)
    has_twitch_cta: Mapped[bool] = mapped_column(Boolean, default=True)
    approval_status: Mapped[str] = mapped_column(String(32), default="pending")  # pending | approved | rejected
    publish_status: Mapped[str] = mapped_column(String(32), default="ready")  # ready | queued | published | failed
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    highlight: Mapped[Optional["Highlight"]] = relationship(back_populates="clips")
    publish_jobs: Mapped[list["PublishJob"]] = relationship(back_populates="clip", cascade="all, delete-orphan")


class PublishJob(Base):
    """Tracks platform upload attempts, scheduling, and published URLs."""

    __tablename__ = "publish_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    clip_id: Mapped[int] = mapped_column(ForeignKey("generated_clips.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(32), default="youtube")
    status: Mapped[str] = mapped_column(String(32), default="queued")  # queued | uploading | published | failed | skipped_safe_mode
    scheduled_for: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    external_video_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    external_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    pinned_comment_posted: Mapped[bool] = mapped_column(Boolean, default=False)
    quota_cost: Mapped[int] = mapped_column(Integer, default=1600)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    clip: Mapped["GeneratedClip"] = relationship(back_populates="publish_jobs")


class BackgroundJob(Base):
    """Persistent, crash-recoverable job queue."""

    __tablename__ = "background_jobs"
    __table_args__ = (
        Index("ix_jobs_status_next_run", "status", "next_run_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_type: Mapped[str] = mapped_column(String(64), index=True)
    payload_json: Mapped[str] = mapped_column(Text, default="{}")
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued")  # queued | running | completed | failed | dead_letter
    priority: Mapped[int] = mapped_column(Integer, default=5)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    worker_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    result_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class WorkerHeartbeat(Base):
    """Tracks cloud/local worker nodes and resource telemetry."""

    __tablename__ = "worker_heartbeats"

    worker_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    hostname: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default="online")
    active_jobs: Mapped[int] = mapped_column(Integer, default=0)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PlatformQuota(Base):
    """Daily API quota tracking per platform."""

    __tablename__ = "platform_quotas"
    __table_args__ = (
        UniqueConstraint("platform", "date_str", name="uq_platform_date"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    platform: Mapped[str] = mapped_column(String(32))
    date_str: Mapped[str] = mapped_column(String(16))
    units_used: Mapped[int] = mapped_column(Integer, default=0)
    daily_limit: Mapped[int] = mapped_column(Integer, default=10000)


class EngineSetting(Base):
    """Runtime-configurable automation settings persisted in DB."""

    __tablename__ = "engine_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(512))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class SystemLog(Base):
    """Structured operational & error logs (never contains secrets)."""

    __tablename__ = "system_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    level: Mapped[str] = mapped_column(String(16), index=True)  # INFO | WARNING | ERROR
    component: Mapped[str] = mapped_column(String(64), index=True)
    message: Mapped[str] = mapped_column(Text)
    details_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
