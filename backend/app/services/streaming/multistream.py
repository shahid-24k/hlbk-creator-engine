"""Modular multi-destination RTMP restreaming manager (single ingest -> N platforms)."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any

from app.config import get_settings, mask_secret


@dataclass
class StreamDestination:
    """Modular streaming platform destination."""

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


class MultistreamManager:
    """Manages single-input, multi-destination streaming configuration."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self._custom_destinations: list[StreamDestination] = []

    def get_destinations(self) -> list[StreamDestination]:
        twitch_key = self.settings.twitch_stream_key
        youtube_key = self.settings.youtube_stream_key

        destinations = [
            StreamDestination(
                id="twitch",
                name=f"Twitch ({self.settings.twitch_channel})",
                rtmp_url="rtmp://live.twitch.tv/app",
                stream_key_masked=mask_secret(twitch_key),
                enabled=bool(twitch_key),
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
                enabled=bool(youtube_key),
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

    def build_ffmpeg_tee_command(self, input_rtmp: str | None = None) -> list[str]:
        """Build an FFmpeg tee muxer command to fan out 1 stream to all enabled platforms."""
        src = input_rtmp or self.settings.rtmp_ingest_url
        targets: list[str] = []
        if self.settings.twitch_stream_key:
            targets.append(f"[f=flv:onfail=ignore]rtmp://live.twitch.tv/app/{self.settings.twitch_stream_key}")
        if self.settings.youtube_stream_key:
            targets.append(f"[f=flv:onfail=ignore]rtmp://a.rtmp.youtube.com/live2/{self.settings.youtube_stream_key}")

        if not targets:
            return []

        return [
            "ffmpeg",
            "-re",
            "-rw_timeout", "5000000",
            "-i", src,
            "-c:v", "copy",
            "-c:a", "copy",
            "-f", "tee",
            "-map", "0:v",
            "-map", "0:a",
            "|".join(targets),
        ]
