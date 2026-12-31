"""YouTube Data API v3 integration, metadata generator, and quota guard."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import EngineSetting, PlatformQuota


def generate_youtube_metadata(
    game_title: str,
    event_label: str,
    format_type: str = "short_9_16",
    ocr_text: str = "",
) -> dict[str, str]:
    """Generate compliant titles, descriptions, hashtags, and pinned comment with Twitch CTA."""
    settings = get_settings()
    game_clean = game_title.strip() or "Gameplay"
    game_tag = "".join(ch for ch in game_clean if ch.isalnum()) or "Gaming"

    if format_type == "short_9_16":
        title = f"{event_label} in {game_clean}! #Shorts"[:100]
        hashtags = f"#Shorts #{game_tag} #gaming #twitch #{settings.twitch_channel}"
    else:
        title = f"{game_clean} Best Highlights | {settings.brand_watermark}"[:100]
        hashtags = f"#{game_tag} #gaming #highlights #twitch #{settings.twitch_channel}"

    context_line = f"\nMoment detected: {event_label}" + (f" ({ocr_text[:80]})" if ocr_text else "")
    description = (
        f"{title}\n"
        f"{context_line}\n\n"
        f"Watch live gameplay on Twitch:\n"
        f"{settings.mandatory_short_cta}\n"
        f"{settings.twitch_url}\n\n"
        f"Powered by {settings.brand_watermark} Creator Engine\n"
        f"{hashtags}"
    )

    pinned_comment = (
        f"Catch these plays live! {settings.mandatory_short_cta} -> {settings.twitch_url}"
    )

    return {
        "title": title,
        "description": description,
        "hashtags": hashtags,
        "pinned_comment": pinned_comment,
    }


class YouTubeClient:
    """Official YouTube Data API v3 client with quota tracking & safe-mode guard."""

    UPLOAD_COST = 1600
    COMMENT_COST = 50
    SCOPES = [
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.force-ssl",
    ]

    def __init__(self) -> None:
        self.settings = get_settings()

    def get_effective_refresh_token(self, db: Session | None = None) -> str:
        """Resolve YouTube refresh token from DB settings first, then env config."""
        if db is not None:
            row = db.get(EngineSetting, "youtube_refresh_token")
            if row and row.value:
                return row.value
        return self.settings.youtube_refresh_token

    def has_refresh_token(self, db: Session | None = None) -> bool:
        return bool(
            self.settings.youtube_client_id
            and self.settings.youtube_client_secret
            and self.get_effective_refresh_token(db)
        )

    @property
    def is_configured(self) -> bool:
        return self.has_refresh_token(None)

    def get_authorize_url(self, state: str) -> str:
        """Build the Google OAuth 2.0 authorization URL for YouTube upload & comment scopes."""
        from urllib.parse import urlencode

        if not self.settings.youtube_client_id:
            raise ValueError("YOUTUBE_CLIENT_ID is not configured")
        params = urlencode(
            {
                "client_id": self.settings.youtube_client_id,
                "redirect_uri": self.settings.youtube_redirect_uri,
                "response_type": "code",
                "scope": " ".join(self.SCOPES),
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "true",
                "state": state,
            }
        )
        return f"https://accounts.google.com/o/oauth2/v2/auth?{params}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        """Exchange Google OAuth authorization code for access & refresh tokens."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.settings.youtube_client_id,
                    "client_secret": self.settings.youtube_client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.settings.youtube_redirect_uri,
                },
            )
            resp.raise_for_status()
            return resp.json()

    @staticmethod
    def _today_str() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def get_quota_status(self, db: Session) -> dict[str, Any]:
        today = self._today_str()
        row = db.scalar(
            select(PlatformQuota).where(
                PlatformQuota.platform == "youtube",
                PlatformQuota.date_str == today,
            )
        )
        used = row.units_used if row else 0
        limit = self.settings.youtube_daily_quota_limit
        return {
            "platform": "youtube",
            "date": today,
            "units_used": used,
            "daily_limit": limit,
            "remaining": max(0, limit - used),
        }

    def _consume_quota(self, db: Session, cost: int) -> None:
        today = self._today_str()
        row = db.scalar(
            select(PlatformQuota).where(
                PlatformQuota.platform == "youtube",
                PlatformQuota.date_str == today,
            )
        )
        if not row:
            row = PlatformQuota(
                platform="youtube",
                date_str=today,
                units_used=0,
                daily_limit=self.settings.youtube_daily_quota_limit,
            )
            db.add(row)
        if row.units_used + cost > row.daily_limit:
            raise RuntimeError(
                f"YouTube daily quota exceeded ({row.units_used}/{row.daily_limit}, need {cost})"
            )
        row.units_used += cost
        db.flush()

    async def _refresh_access_token(self, db: Session | None = None) -> str:
        refresh_token = self.get_effective_refresh_token(db)
        if not refresh_token:
            raise RuntimeError("YouTube refresh token is not configured")
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": self.settings.youtube_client_id,
                    "client_secret": self.settings.youtube_client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            resp.raise_for_status()
            return resp.json()["access_token"]

    async def upload_video(
        self,
        db: Session,
        file_path: str,
        title: str,
        description: str,
        tags: list[str],
        pinned_comment: str,
        privacy_status: str | None = None,
        scheduled_for: datetime | None = None,
    ) -> dict[str, Any]:
        """Upload a Short or 16:9 video via YouTube Data API v3 streaming resumable upload."""
        video_file = Path(file_path)
        if not video_file.exists():
            raise FileNotFoundError(f"Rendered clip not found: {file_path}")

        # Safety guard: never publish to real channels in dev safe mode or without credentials
        if self.settings.dev_safe_mode or not self.has_refresh_token(db):
            reason = "DEV_SAFE_MODE=true" if self.settings.dev_safe_mode else "YouTube OAuth credentials not configured"
            return {
                "simulated": True,
                "status": "skipped_safe_mode",
                "reason": reason,
                "external_video_id": None,
                "external_url": None,
                "pinned_comment_posted": False,
                "quota_cost": 0,
            }

        self._consume_quota(db, self.UPLOAD_COST)
        token = await self._refresh_access_token(db)
        privacy = "private" if scheduled_for else (privacy_status or self.settings.youtube_default_privacy)

        status_obj: dict[str, Any] = {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        }
        if scheduled_for:
            status_obj["publishAt"] = scheduled_for.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        metadata = {
            "snippet": {
                "title": title[:100],
                "description": description[:5000],
                "tags": tags[:15],
                "categoryId": "20",  # Gaming
            },
            "status": status_obj,
        }

        file_size = video_file.stat().st_size

        async def _stream_chunks(chunk_size: int = 4 * 1024 * 1024):
            with video_file.open("rb") as f:
                while chunk := f.read(chunk_size):
                    yield chunk

        async with httpx.AsyncClient(timeout=300.0) as client:
            init_resp = await client.post(
                "https://www.googleapis.com/upload/youtube/v3/videos",
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(file_size),
                    "X-Upload-Content-Type": "video/mp4",
                },
                json=metadata,
            )
            init_resp.raise_for_status()
            upload_url = init_resp.headers["Location"]

            up_resp = await client.put(
                upload_url,
                headers={"Content-Type": "video/mp4", "Content-Length": str(file_size)},
                content=_stream_chunks(),
            )
            up_resp.raise_for_status()
            video_data = up_resp.json()
            video_id = video_data["id"]

            # Note: YouTube Data API v3 supports inserting a top-level comment,
            # but has no public endpoint to pin a comment (pinning is Studio-only).
            comment_posted = False
            try:
                self._consume_quota(db, self.COMMENT_COST)
                c_resp = await client.post(
                    "https://www.googleapis.com/youtube/v3/commentThreads",
                    params={"part": "snippet"},
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "snippet": {
                            "videoId": video_id,
                            "topLevelComment": {
                                "snippet": {"textOriginal": pinned_comment}
                            },
                        }
                    },
                )
                comment_posted = c_resp.status_code in (200, 201)
            except Exception:
                comment_posted = False

            return {
                "simulated": False,
                "status": "published",
                "external_video_id": video_id,
                "external_url": f"https://youtube.com/watch?v={video_id}",
                "pinned_comment_posted": comment_posted,
                "quota_cost": self.UPLOAD_COST + (self.COMMENT_COST if comment_posted else 0),
            }

    async def get_upload_status(self, video_id: str) -> dict[str, Any]:
        """Poll YouTube video upload & processing status."""
        if not self.is_configured:
            return {"configured": False, "video_id": video_id}
        token = await self._refresh_access_token()
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                "https://www.googleapis.com/youtube/v3/videos",
                params={"part": "status,processingDetails", "id": video_id},
                headers={"Authorization": f"Bearer {token}"},
            )
            resp.raise_for_status()
            items = resp.json().get("items", [])
            return items[0] if items else {"video_id": video_id, "not_found": True}
