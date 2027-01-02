"""YouTube Live paired dual-format (16:9 horizontal + 9:16 vertical Shorts feed) manager."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import EngineSetting
from app.services.integrations.youtube_client import YouTubeClient


class YouTubeLiveManager:
    """Manages ONE paired YouTube Live broadcast supporting both 16:9 and 9:16 dual-stream feeds."""

    API_BASE = "https://www.googleapis.com/youtube/v3"

    def __init__(self) -> None:
        self.yt = YouTubeClient()

    @staticmethod
    def _has_vertical_encoder_key(db: Session) -> bool:
        row = db.get(EngineSetting, "youtube_vertical_stream_key")
        if row and row.value:
            return True
        return bool(get_settings().youtube_vertical_stream_key)

    async def get_live_status(self, db: Session) -> dict[str, Any]:
        """Query the single paired YouTube live broadcast and vertical dual-stream readiness."""
        has_vert_key = self._has_vertical_encoder_key(db)
        if not self.yt.has_refresh_token(db):
            return {
                "configured": False,
                "paired_broadcast": False,
                "watch_url": None,
                "horizontal": {"status": "unconfigured", "live": False, "broadcast_id": None, "watch_url": None},
                "vertical": {"status": "unconfigured", "live": False, "encoder_configured": has_vert_key, "broadcast_id": None, "watch_url": None},
            }

        saved_bid = (db.get(EngineSetting, "yt_horizontal_broadcast_id") or EngineSetting(value="")).value

        try:
            token = await self.yt._refresh_access_token(db)
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(
                    f"{self.API_BASE}/liveBroadcasts",
                    params={"part": "id,snippet,status,contentDetails", "mine": "true", "broadcastType": "all"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                items = resp.json().get("items", [])

            active_broadcast = None
            for b in items:
                life_cycle = b.get("status", {}).get("lifeCycleStatus", "")
                if life_cycle not in ("live", "testing", "ready", "created"):
                    continue
                if life_cycle == "live" or (saved_bid and b.get("id") == saved_bid) or active_broadcast is None:
                    active_broadcast = b
                    if life_cycle == "live":
                        break

            if not active_broadcast:
                return {
                    "configured": True,
                    "paired_broadcast": False,
                    "watch_url": None,
                    "horizontal": {"status": "offline", "live": False, "broadcast_id": saved_bid or None, "watch_url": None},
                    "vertical": {
                        "status": "offline" if has_vert_key else "auto_or_key_needed",
                        "live": False,
                        "encoder_configured": has_vert_key,
                        "broadcast_id": saved_bid or None,
                        "watch_url": None,
                    },
                }

            bid = active_broadcast["id"]
            life_cycle = active_broadcast.get("status", {}).get("lifeCycleStatus", "ready")
            is_live = life_cycle == "live"
            watch_url = f"https://youtube.com/watch?v={bid}"

            return {
                "configured": True,
                "paired_broadcast": True,
                "watch_url": watch_url,
                "horizontal": {
                    "status": life_cycle,
                    "live": is_live,
                    "broadcast_id": bid,
                    "watch_url": watch_url,
                },
                "vertical": {
                    "status": life_cycle if has_vert_key else "auto_mode",
                    "live": is_live if has_vert_key else False,
                    "encoder_configured": has_vert_key,
                    "broadcast_id": bid,
                    "watch_url": watch_url,
                },
            }
        except Exception as exc:
            return {
                "configured": True,
                "paired_broadcast": bool(saved_bid),
                "error": f"YouTube Live API error: {type(exc).__name__}",
                "horizontal": {"status": "unknown", "live": False, "broadcast_id": saved_bid or None, "watch_url": None},
                "vertical": {"status": "unknown", "live": False, "encoder_configured": has_vert_key, "broadcast_id": saved_bid or None, "watch_url": None},
            }

    async def ensure_dual_broadcasts(
        self,
        db: Session,
        title_base: str = "HLBK_24K Live Gameplay",
        privacy_status: str = "public",
    ) -> dict[str, Any]:
        """Idempotently ensure ONE paired YouTube liveBroadcast + primary 16:9 liveStream (never creates duplicate broadcasts)."""
        if not self.yt.has_refresh_token(db):
            raise RuntimeError("YouTube OAuth refresh token is not configured")

        status = await self.get_live_status(db)
        horiz = status.get("horizontal", {})
        if horiz.get("broadcast_id") and horiz.get("status") in ("live", "ready", "created", "testing"):
            return {
                "reused": True,
                "paired_broadcast": True,
                "broadcast_id": horiz["broadcast_id"],
                "watch_url": horiz["watch_url"],
                "vertical_encoder_configured": self._has_vertical_encoder_key(db),
            }

        token = await self.yt._refresh_access_token(db)
        async with httpx.AsyncClient(timeout=20.0) as client:
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

            stream_resp = await client.post(
                f"{self.API_BASE}/liveStreams",
                params={"part": "snippet,cdn,status"},
                headers=headers,
                json={
                    "snippet": {"title": "HLBK_24K Primary Stream (16:9)"},
                    "cdn": {"frameRate": "60fps", "ingestionType": "rtmp", "resolution": "1080p"},
                },
            )
            stream_resp.raise_for_status()
            stream_data = stream_resp.json()
            stream_id = stream_data["id"]
            ingestion = stream_data.get("cdn", {}).get("ingestionInfo", {})
            stream_key = ingestion.get("streamName", "")

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            b_resp = await client.post(
                f"{self.API_BASE}/liveBroadcasts",
                params={"part": "snippet,status,contentDetails"},
                headers=headers,
                json={
                    "snippet": {
                        "title": title_base[:100],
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

            for k, v in (("yt_horizontal_broadcast_id", broadcast_id), ("youtube_stream_key", stream_key)):
                if v:
                    row = db.get(EngineSetting, k)
                    if not row:
                        db.add(EngineSetting(key=k, value=v))
                    else:
                        row.value = v

        db.commit()
        return {
            "reused": False,
            "paired_broadcast": True,
            "broadcast_id": broadcast_id,
            "watch_url": f"https://youtube.com/watch?v={broadcast_id}",
            "ingestion_address": ingestion.get("ingestionAddress", "rtmp://a.rtmp.youtube.com/live2"),
            "vertical_encoder_configured": self._has_vertical_encoder_key(db),
        }

    async def update_active_broadcast_metadata(
        self,
        db: Session,
        title: str,
        description: str,
    ) -> dict[str, Any]:
        """Find the active YouTube broadcast (e.g. created by Restream) and update ONLY title & description.

        Preserves existing privacy, category, and other broadcast settings; never creates a second broadcast.
        Raises RuntimeError if no active broadcast exists yet so the job queue retries.
        """
        if not self.yt.has_refresh_token(db):
            raise RuntimeError("YouTube OAuth refresh token not configured")

        token = await self.yt._refresh_access_token(db)
        headers = {"Authorization": f"Bearer {token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{self.API_BASE}/liveBroadcasts",
                params={"part": "id,snippet,status", "mine": "true", "broadcastType": "all"},
                headers=headers,
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])

            active_broadcast = None
            priority_order = {"live": 0, "testing": 1, "ready": 2, "created": 3}
            best_rank = 99
            for b in items:
                life_cycle = b.get("status", {}).get("lifeCycleStatus", "")
                if life_cycle not in priority_order:
                    continue
                rank = priority_order[life_cycle]
                if rank < best_rank:
                    best_rank = rank
                    active_broadcast = b

            if not active_broadcast:
                raise RuntimeError("Active YouTube broadcast not found yet; will retry")

            bid = active_broadcast["id"]
            snippet = dict(active_broadcast.get("snippet") or {})
            snippet["title"] = title[:100]
            snippet["description"] = description[:5000]

            put_resp = await client.put(
                f"{self.API_BASE}/liveBroadcasts",
                params={"part": "id,snippet"},
                headers=headers,
                json={"id": bid, "snippet": snippet},
            )
            put_resp.raise_for_status()
            return {
                "updated": True,
                "broadcast_id": bid,
                "watch_url": f"https://youtube.com/watch?v={bid}",
                "title": snippet["title"],
                "privacy_status": (active_broadcast.get("status") or {}).get("privacyStatus"),
            }
