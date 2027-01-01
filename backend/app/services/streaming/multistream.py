"""Modular multi-destination RTMP restreaming manager (single ingest -> N platforms)."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings, mask_secret
from app.models import EngineSetting


@dataclass
class StreamDestination:
    """Modular streaming platform destination (never exposes raw stream key)."""

    id: str
    name: str
    rtmp_url: str
    stream_key_masked: str
    enabled: bool
    configured: bool
    max_bitrate_kbps: int = 6000
    target_fps: int = 60
    target_resolution: str = "1920x1080"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _get_db_setting(db: Session | None, key: str, default: str = "") -> str:
    if db is None:
        return default
    row = db.get(EngineSetting, key)
    return row.value if row else default


class MultistreamManager:
    """Manages single-input, multi-destination streaming configuration."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self._custom_destinations: list[StreamDestination] = []

    def resolve_stream_key(self, dest_id: str, db: Session | None = None) -> str:
        """Resolve stream key from DB EngineSetting first, then env config."""
        db_val = _get_db_setting(db, f"{dest_id}_stream_key", "")
        if db_val:
            return db_val
        if dest_id == "twitch":
            return self.settings.twitch_stream_key
        if dest_id == "youtube":
            return self.settings.youtube_stream_key
        return ""

    def is_destination_enabled(self, dest_id: str, db: Session | None = None) -> bool:
        key = self.resolve_stream_key(dest_id, db)
        if not key:
            return False
        flag = _get_db_setting(db, f"{dest_id}_rtmp_enabled", "true")
        return flag.lower() == "true"

    def get_destinations(self, db: Session | None = None) -> list[StreamDestination]:
        twitch_key = self.resolve_stream_key("twitch", db)
        youtube_key = self.resolve_stream_key("youtube", db)

        destinations = [
            StreamDestination(
                id="twitch",
                name=f"Twitch ({self.settings.twitch_channel})",
                rtmp_url="rtmp://live.twitch.tv/app",
                stream_key_masked=mask_secret(twitch_key),
                enabled=self.is_destination_enabled("twitch", db),
                configured=bool(twitch_key),
                max_bitrate_kbps=6000,
                target_fps=60,
                target_resolution="1920x1080",
            ),
            StreamDestination(
                id="youtube",
                name="YouTube Live",
                rtmp_url="rtmp://a.rtmp.youtube.com/live2",
                stream_key_masked=mask_secret(youtube_key),
                enabled=self.is_destination_enabled("youtube", db),
                configured=bool(youtube_key),
                max_bitrate_kbps=9000,
                target_fps=60,
                target_resolution="1920x1080",
            ),
        ]
        destinations.extend(self._custom_destinations)
        return destinations

    def register_destination(self, dest: StreamDestination) -> None:
        """Register a future streaming platform destination modularly."""
        self._custom_destinations = [d for d in self._custom_destinations if d.id != dest.id]
        self._custom_destinations.append(dest)

    def build_ffmpeg_tee_command(self, input_rtmp: str | None = None, db: Session | None = None) -> list[str]:
        """Build an FFmpeg tee muxer command to fan out 1 stream to all enabled platforms."""
        src = input_rtmp or self.settings.rtmp_ingest_url
        targets: list[str] = []

        slave_opts = "f=flv:flvflags=no_duration_filesize:use_fifo=1:fifo_options=attempt_recovery=1\\:drop_pkts_on_overflow=1:onfail=ignore"
        twitch_key = self.resolve_stream_key("twitch", db)
        if twitch_key and self.is_destination_enabled("twitch", db):
            targets.append(f"[{slave_opts}]rtmp://live.twitch.tv/app/{twitch_key}")

        youtube_key = self.resolve_stream_key("youtube", db)
        if youtube_key and self.is_destination_enabled("youtube", db):
            targets.append(f"[{slave_opts}]rtmp://a.rtmp.youtube.com/live2/{youtube_key}")

        if not targets:
            return []

        return [
            "ffmpeg",
            "-fflags", "+genpts",
            "-analyzeduration", "500000",
            "-probesize", "500000",
            "-rw_timeout", "5000000",
            "-i", src,
            "-c:v", "copy",
            "-c:a", "copy",
            "-f", "tee",
            "-map", "0:v",
            "-map", "0:a",
            "|".join(targets),
        ]
