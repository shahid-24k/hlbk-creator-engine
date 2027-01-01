"""YouTube Live dual-format (16:9 horizontal + 9:16 vertical Shorts feed) broadcast manager."""
from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.models import EngineSetting
from app.services.integrations.youtube_client import YouTubeClient


class YouTubeLiveManager:
    """Manages YouTube 16:9 horizontal and 9:16 vertical live broadcasts without duplicates."""

    API_BASE = "https://www.googleapis.com/youtube/v3"

    def __init__(self) -> None:
        self.yt = YouTubeClient()

    async def get_live_status(self, db: Session) -> dict[str, Any]:
        """Query active/upcoming YouTube broadcasts and classify horizontal vs vertical."""
        if not self.yt.has_refresh_token(db):
            return {
                "configured": False,
                "horizontal": {"status": "unconfigured", "live": False, "broadcast_id": None, "watch_url": None},
                "vertical": {"status": "unconfigured", "live": False, "broadcast_id": None, "watch_url": None},
            }

        horiz_id = (db.get(EngineSetting, "yt_horizontal_broadcast_id") or EngineSetting(value="")).value
        vert_id = (db.get(EngineSetting, "yt_vertical_broadcast_id") or EngineSetting(value="")).value

        try:
            token = await self.yt._refresh_access_token(db)
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(
                    f"{self.API_BASE}/liveBroadcasts",
                    params={"part": "id,snippet,status", "mine": "true", "broadcastType": "all"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                items = resp.json().get("items", [])

            horiz_info = {"status": "offline", "live": False, "broadcast_id": horiz_id or None, "watch_url": None}
            vert_info = {"status": "offline", "live": False, "broadcast_id": vert_id or None, "watch_url": None}

            for b in items:
                bid = b.get("id")
                life_cycle = b.get("status", {}).get("lifeCycleStatus", "")
                title = b.get("snippet", {}).get("title", "")
                is_live = life_cycle == "live"
                is_active = life_cycle in ("live", "testing", "ready", "created")
                if not is_active:
                    continue

                is_vert = (vert_id and bid == vert_id) or ("[vertical]" in title.lower()) or ("#shorts" in title.lower())
                target = vert_info if is_vert else horiz_info
                if is_live or not target["live"]:
                    target["status"] = life_cycle
                    target["live"] = is_live
                    target["broadcast_id"] = bid
                    target["watch_url"] = f"https://youtube.com/watch?v={bid}"

            return {"configured": True, "horizontal": horiz_info, "vertical": vert_info}
        except Exception as exc:
            return {
                "configured": True,
                "error": f"YouTube Live API error: {type(exc).__name__}",
                "horizontal": {"status": "unknown", "live": False, "broadcast_id": horiz_id or None, "watch_url": None},
                "vertical": {"status": "unknown", "live": False, "broadcast_id": vert_id or None, "watch_url": None},
            }

    async def ensure_dual_broadcasts(
        self,
        db: Session,
        title_base: str = "HLBK_24K Live Gameplay",
        privacy_status: str = "public",
    ) -> dict[str, Any]:
        """Idempotently ensure 1 horizontal (16:9) + 1 vertical (9:16) YouTube live broadcast & stream key."""
        if not self.yt.has_refresh_token(db):
            raise RuntimeError("YouTube OAuth refresh token is not configured")

        status = await self.get_live_status(db)
        token = await self.yt._refresh_access_token(db)
        results: dict[str, Any] = {}

        async with httpx.AsyncClient(timeout=20.0) as client:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

            for mode_key, suffix, res_fmt, setting_b_key, setting_s_key in (
                ("horizontal", "", "1080p", "yt_horizontal_broadcast_id", "youtube_stream_key"),
                ("vertical", " [Vertical] #Shorts", "1080p", "yt_vertical_broadcast_id", "youtube_vertical_stream_key"),
            ):
                existing = status.get(mode_key, {})
                if existing.get("broadcast_id") and existing.get("status") in ("live", "ready", "created", "testing"):
                    results[mode_key] = {"reused": True, **existing}
                    continue

                # Create persistent reusable stream ingestion key
                stream_resp = await client.post(
                    f"{self.API_BASE}/liveStreams",
                    params={"part": "snippet,cdn,status"},
                    headers=headers,
                    json={
                        "snippet": {"title": f"HLBK_24K {mode_key.title()} Stream"},
                        "cdn": {
                            "frameRate": "60fps",
                            "ingestionType": "rtmp",
                            "resolution": res_fmt,
                        },
                    },
                )
                stream_resp.raise_for_status()
                stream_data = stream_resp.json()
                stream_id = stream_data["id"]
                ingestion = stream_data.get("cdn", {}).get("ingestionInfo", {})
                stream_key = ingestion.get("streamName", "")

                from datetime import datetime, timezone
                now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                b_resp = await client.post(
                    f"{self.API_BASE}/liveBroadcasts",
                    params={"part": "snippet,status,contentDetails"},
                    headers=headers,
                    json={
                        "snippet": {
                            "title": f"{title_base}{suffix}"[:100],
                            "scheduledStartTime": now_iso,
                            "description": "LIVE ON TWITCH: hlbk_24k -> https://twitch.tv/hlbk_24k",
                        },
                        "status": {"privacyStatus": privacy_status, "selfDeclaredMadeForKids": False},
                        "contentDetails": {"enableAutoStart": True, "enableAutoStop": True},
                    },
                )
                b_resp.raise_for_status()
                broadcast_id = b_resp.json()["id"]

                bind_resp = await client.post(
                    f"{self.API_BASE}/liveBroadcasts/bind",
                    params={"id": broadcast_id, "part": "id,contentDetails", "streamId": stream_id},
                    headers=headers,
                )
                bind_resp.raise_for_status()

                for k, v in ((setting_b_key, broadcast_id), (setting_s_key, stream_key)):
                    if v:
                        row = db.get(EngineSetting, k)
                        if not row:
                            db.add(EngineSetting(key=k, value=v))
                        else:
                            row.value = v

                results[mode_key] = {
                    "reused": False,
                    "broadcast_id": broadcast_id,
                    "watch_url": f"https://youtube.com/watch?v={broadcast_id}",
                    "ingestion_address": ingestion.get("ingestionAddress", "rtmp://a.rtmp.youtube.com/live2"),
                }

        db.commit()
        return results
