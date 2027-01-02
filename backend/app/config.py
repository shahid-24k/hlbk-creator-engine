"""Configuration management for HLBK Creator Engine."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def mask_secret(value: str | None) -> str:
    """Return a safely masked representation of a secret for UI/logs."""
    if not value:
        return ""
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}***{value[-3:]}"


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environment & Safety
    app_env: Literal["development", "staging", "production"] = "development"
    dev_safe_mode: bool = True
    publishing_mode: Literal["approval", "autonomous"] = "approval"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: str = "*"
    api_auth_token: str = ""
    embedded_worker: bool = False
    allowed_ingest_dirs: str = ""

    # Creator Identity
    twitch_channel: str = "hlbk_24k"
    twitch_url: str = "https://twitch.tv/hlbk_24k"
    brand_watermark: str = "HLBK_24K"
    mandatory_short_cta: str = "LIVE ON TWITCH: hlbk_24k"

    # Database & Queue
    database_url: str = "sqlite:///./data/hlbk_engine.db"
    redis_url: str = ""

    # Storage & Resource Limits
    storage_root: str = "./data/storage"
    temp_dir: str = "./data/temp"
    max_storage_gb: float = 25.0
    temp_retention_hours: int = 12
    max_concurrent_workers: int = 2
    ffmpeg_threads: int = 2
    ffmpeg_preset: str = "veryfast"
    short_width: int = 720
    short_height: int = 1280
    comp_width: int = 1280
    comp_height: int = 720
    render_fps: int = 30
    job_lease_seconds: int = 300
    job_max_attempts: int = 3

    # OBS & Multistreaming
    obs_ws_url: str = "ws://localhost:4455"
    obs_ws_password: str = ""
    obs_bridge_token: str = ""
    obs_bridge_stale_sec: int = 15
    rtmp_ingest_url: str = "rtmp://localhost:1935/live/hlbk_stream"
    twitch_stream_key: str = ""
    youtube_stream_key: str = ""
    youtube_vertical_stream_key: str = ""

    # Optional S3 / Cloudflare R2 Persistent Cloud Storage
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_public_base_url: str = ""

    # Twitch API
    twitch_client_id: str = ""
    twitch_client_secret: str = ""
    twitch_access_token: str = ""
    twitch_refresh_token: str = ""
    twitch_redirect_uri: str = "http://localhost:8000/api/auth/twitch/callback"
    twitch_eventsub_secret: str = ""

    # YouTube Data API v3
    youtube_client_id: str = ""
    youtube_client_secret: str = ""
    youtube_refresh_token: str = ""
    youtube_redirect_uri: str = "https://hlbk-creator-engine-api.onrender.com/api/auth/youtube/callback"
    youtube_daily_quota_limit: int = 10000
    youtube_default_privacy: Literal["public", "unlisted", "private"] = "public"
    youtube_publish_schedule_cron: str = "0 */4 * * *"

    # Highlight Engine
    highlight_min_score: float = Field(default=0.55, ge=0.0, le=1.0)
    highlight_pre_roll_sec: float = 8.0
    highlight_post_roll_sec: float = 6.0
    highlight_min_duration_sec: float = 15.0
    highlight_max_duration_sec: float = 58.0
    ocr_enabled: bool = True

    def ensure_directories(self) -> None:
        """Create required local storage and database directories."""
        for p in [
            self.storage_root,
            f"{self.storage_root}/streams",
            f"{self.storage_root}/clips",
            f"{self.storage_root}/compilations",
            f"{self.storage_root}/thumbnails",
            self.temp_dir,
            "./data",
        ]:
            Path(p).mkdir(parents=True, exist_ok=True)

    def safe_summary(self) -> dict:
        """Return non-sensitive config summary for API/UI."""
        return {
            "app_env": self.app_env,
            "dev_safe_mode": self.dev_safe_mode,
            "publishing_mode": self.publishing_mode,
            "twitch_channel": self.twitch_channel,
            "twitch_url": self.twitch_url,
            "mandatory_short_cta": self.mandatory_short_cta,
            "database_backend": "postgresql" if "postgres" in self.database_url else "sqlite",
            "max_storage_gb": self.max_storage_gb,
            "youtube_daily_quota_limit": self.youtube_daily_quota_limit,
            "twitch_configured": bool(self.twitch_client_id and (self.twitch_access_token or self.twitch_client_secret)),
            "youtube_configured": bool(self.youtube_client_id and self.youtube_client_secret and self.youtube_refresh_token),
            "obs_ws_url": self.obs_ws_url,
            "twitch_client_id_masked": mask_secret(self.twitch_client_id),
            "youtube_client_id_masked": mask_secret(self.youtube_client_id),
        }


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_directories()
    return settings
