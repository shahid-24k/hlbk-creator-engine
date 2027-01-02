"""Twitch Helix API client for channel monitoring, VODs, and clips."""
from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings


class TwitchClient:
    """Official Twitch Helix API integration for hlbk_24k."""

    BASE_URL = "https://api.twitch.tv/helix"
    _cached_app_token: str = ""
    _cached_app_token_exp: float = 0.0

    def __init__(self) -> None:
        self.settings = get_settings()

    @property
    def is_configured(self) -> bool:
        return bool(self.settings.twitch_client_id and (self.settings.twitch_access_token or self.settings.twitch_client_secret))

    def get_authorize_url(self, state: str) -> str:
        """Build the Twitch OAuth2 Authorization Code URL using the configured redirect URI."""
        from urllib.parse import urlencode

        if not self.settings.twitch_client_id:
            raise ValueError("TWITCH_CLIENT_ID is not configured")
        params = urlencode(
            {
                "response_type": "code",
                "client_id": self.settings.twitch_client_id,
                "redirect_uri": self.settings.twitch_redirect_uri,
                "scope": "channel:manage:clips clips:edit channel:manage:broadcast user:read:email",
                "state": state,
            }
        )
        return f"https://id.twitch.tv/oauth2/authorize?{params}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        """Exchange an authorization code for user access & refresh tokens."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://id.twitch.tv/oauth2/token",
                data={
                    "client_id": self.settings.twitch_client_id,
                    "client_secret": self.settings.twitch_client_secret,
                    "code": code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.settings.twitch_redirect_uri,
                },
            )
            resp.raise_for_status()
            return resp.json()

    async def refresh_user_token(self, refresh_token: str) -> dict[str, Any]:
        """Refresh an expired Twitch user OAuth token."""
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                "https://id.twitch.tv/oauth2/token",
                data={
                    "client_id": self.settings.twitch_client_id,
                    "client_secret": self.settings.twitch_client_secret,
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                },
            )
            resp.raise_for_status()
            return resp.json()

    async def _get_app_token(self, force_refresh: bool = False) -> str:
        import time

        if self.settings.twitch_access_token and not force_refresh:
            return self.settings.twitch_access_token

        now = time.time()
        if not force_refresh and TwitchClient._cached_app_token and now < TwitchClient._cached_app_token_exp:
            return TwitchClient._cached_app_token

        if not (self.settings.twitch_client_id and self.settings.twitch_client_secret):
            if self.settings.twitch_access_token:
                return self.settings.twitch_access_token
            raise RuntimeError("Twitch client credentials not configured")

        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                "https://id.twitch.tv/oauth2/token",
                data={
                    "client_id": self.settings.twitch_client_id,
                    "client_secret": self.settings.twitch_client_secret,
                    "grant_type": "client_credentials",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            token = data["access_token"]
            expires_in = int(data.get("expires_in", 3600))
            TwitchClient._cached_app_token = token
            TwitchClient._cached_app_token_exp = now + max(60, expires_in - 120)
            return token

    async def _headers(self, force_refresh: bool = False) -> dict[str, str]:
        token = await self._get_app_token(force_refresh=force_refresh)
        return {
            "Client-ID": self.settings.twitch_client_id,
            "Authorization": f"Bearer {token}",
        }

    async def get_channel_status(self) -> dict[str, Any]:
        """Return live status and metadata for the configured Twitch channel."""
        login = self.settings.twitch_channel
        if not self.is_configured:
            return {
                "configured": False,
                "mode": "mock",
                "channel": login,
                "url": self.settings.twitch_url,
                "is_live": False,
                "game_name": "Any Game (Universal Mode)",
                "viewer_count": 0,
                "title": "Configure TWITCH_CLIENT_ID & TWITCH_CLIENT_SECRET for live Helix telemetry",
            }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                headers = await self._headers()
                user_resp = await client.get(f"{self.BASE_URL}/users", params={"login": login}, headers=headers)
                if user_resp.status_code == 401 and self.settings.twitch_client_secret:
                    headers = await self._headers(force_refresh=True)
                    user_resp = await client.get(f"{self.BASE_URL}/users", params={"login": login}, headers=headers)
                user_resp.raise_for_status()
                users = user_resp.json().get("data", [])
                if not users:
                    return {"configured": True, "channel": login, "url": self.settings.twitch_url, "is_live": False, "error": "User not found"}
                user = users[0]

                stream_resp = await client.get(f"{self.BASE_URL}/streams", params={"user_id": user["id"]}, headers=headers)
                stream_resp.raise_for_status()
                streams = stream_resp.json().get("data", [])
                live = streams[0] if streams else None
                return {
                    "configured": True,
                    "mode": "live",
                    "user_id": user["id"],
                    "channel": login,
                    "display_name": user.get("display_name", login),
                    "url": self.settings.twitch_url,
                    "is_live": bool(live),
                    "game_name": live.get("game_name") if live else "Offline",
                    "viewer_count": live.get("viewer_count", 0) if live else 0,
                    "title": live.get("title", "") if live else "",
                    "started_at": live.get("started_at") if live else None,
                }
        except httpx.HTTPStatusError as exc:
            return {
                "configured": True,
                "mode": "error",
                "channel": login,
                "url": self.settings.twitch_url,
                "is_live": False,
                "game_name": "Unavailable",
                "viewer_count": 0,
                "title": "",
                "error": f"Twitch OAuth/Helix HTTP {exc.response.status_code}",
            }
        except Exception as exc:
            return {
                "configured": True,
                "mode": "error",
                "channel": login,
                "url": self.settings.twitch_url,
                "is_live": False,
                "game_name": "Unavailable",
                "viewer_count": 0,
                "title": "",
                "error": f"Twitch API error: {type(exc).__name__}",
            }

    async def get_recent_vods(self, limit: int = 10) -> list[dict[str, Any]]:
        """Fetch recent archived VODs for the channel."""
        if not self.is_configured:
            return []
        status = await self.get_channel_status()
        user_id = status.get("user_id")
        if not user_id:
            return []
        async with httpx.AsyncClient(timeout=10.0) as client:
            headers = await self._headers()
            resp = await client.get(
                f"{self.BASE_URL}/videos",
                params={"user_id": user_id, "type": "archive", "first": limit},
                headers=headers,
            )
            resp.raise_for_status()
            return resp.json().get("data", [])

    async def get_recent_clips(self, limit: int = 10) -> list[dict[str, Any]]:
        """Fetch recent Twitch clips for the channel."""
        if not self.is_configured:
            return []
        status = await self.get_channel_status()
        user_id = status.get("user_id")
        if not user_id:
            return []
        async with httpx.AsyncClient(timeout=10.0) as client:
            headers = await self._headers()
            resp = await client.get(
                f"{self.BASE_URL}/clips",
                params={"broadcaster_id": user_id, "first": limit},
                headers=headers,
            )
            resp.raise_for_status()
            return resp.json().get("data", [])

    async def create_clip_from_vod(
        self,
        vod_id: str,
        vod_offset: int,
        duration: float = 30.0,
        title: str = "",
        db: Any = None,
    ) -> dict[str, Any]:
        """Create a Twitch Clip from an offline VOD via POST https://api.twitch.tv/helix/videos/clips.

        Requires a User Access Token with `channel:manage:clips` (or `editor:manage:clips`).
        `vod_offset` is the zero-based end timestamp in seconds and must be >= `duration`.
        """
        from app.models import EngineSetting

        user_token = ""
        refresh_tok = ""
        if db is not None:
            row = db.get(EngineSetting, "twitch_user_access_token")
            r_row = db.get(EngineSetting, "twitch_user_refresh_token")
            user_token = row.value if row else ""
            refresh_tok = r_row.value if r_row else ""
        if not user_token:
            user_token = self.settings.twitch_access_token
        if not user_token:
            return {
                "created": False,
                "status": "unconfigured",
                "reason": "Twitch User OAuth token with channel:manage:clips scope required (authorize at /api/auth/twitch/login)",
            }

        status = await self.get_channel_status()
        broadcaster_id = status.get("user_id")
        if not broadcaster_id:
            return {"created": False, "status": "failed", "reason": "Unable to resolve Twitch broadcaster_id"}

        dur_clamped = round(max(5.0, min(60.0, float(duration))), 1)
        end_offset = max(int(round(dur_clamped)), int(vod_offset))
        params: dict[str, Any] = {
            "broadcaster_id": str(broadcaster_id),
            "editor_id": str(broadcaster_id),
            "vod_id": str(vod_id),
            "vod_offset": end_offset,
            "duration": dur_clamped,
        }
        if title:
            params["title"] = title[:100]

        async with httpx.AsyncClient(timeout=20.0) as client:
            headers = {"Client-ID": self.settings.twitch_client_id, "Authorization": f"Bearer {user_token}"}
            resp = await client.post(f"{self.BASE_URL}/videos/clips", params=params, headers=headers)
            if resp.status_code == 401 and refresh_tok and self.settings.twitch_client_secret:
                refreshed = await self.refresh_user_token(refresh_tok)
                user_token = refreshed.get("access_token", "")
                if user_token and db is not None:
                    db.merge(EngineSetting(key="twitch_user_access_token", value=user_token))
                    if refreshed.get("refresh_token"):
                        db.merge(EngineSetting(key="twitch_user_refresh_token", value=refreshed["refresh_token"]))
                    db.flush()
                headers["Authorization"] = f"Bearer {user_token}"
                resp = await client.post(f"{self.BASE_URL}/videos/clips", params=params, headers=headers)

            if resp.status_code in (401, 403):
                return {
                    "created": False,
                    "status": "auth_required",
                    "reason": f"Twitch VOD clip rejected ({resp.status_code}): re-authorize at /api/auth/twitch/login for channel:manage:clips scope",
                }
            resp.raise_for_status()
            data = resp.json().get("data", [])
            clip = data[0] if data else None
            clip_id = clip.get("id") if clip else None
            return {
                "created": bool(clip_id),
                "status": "published" if clip_id else "manual_review",
                "reason": None if clip_id else "Twitch 2xx response missing clip_id; verify on Twitch before retrying",
                "clip": clip,
                "clip_id": clip_id,
                "edit_url": clip.get("edit_url") if clip else None,
                "url": f"https://clips.twitch.tv/{clip_id}" if clip_id else None,
            }

    @staticmethod
    def download_vod(vod_url: str, output_path: str) -> str:
        """Download a Twitch VOD to local/cloud storage via yt-dlp."""
        import shutil
        import subprocess
        from pathlib import Path

        if not shutil.which("yt-dlp"):
            raise RuntimeError("yt-dlp binary not found in PATH")
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        cmd = [
            "yt-dlp",
            "--no-part",
            "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best",
            "--merge-output-format", "mp4",
            "-o", str(out),
            vod_url,
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=1800)
        if proc.returncode != 0 or not out.exists():
            raise RuntimeError(f"yt-dlp VOD download failed: {proc.stderr[-400:]}")
        return str(out)

    async def list_eventsub_subscriptions(self) -> list[dict[str, Any]]:
        """List Twitch EventSub subscriptions for the configured app."""
        if not (self.settings.twitch_client_id and self.settings.twitch_client_secret):
            return []
        async with httpx.AsyncClient(timeout=15.0) as client:
            headers = await self._headers()
            resp = await client.get(f"{self.BASE_URL}/eventsub/subscriptions", headers=headers)
            resp.raise_for_status()
            return resp.json().get("data", [])

    async def update_channel_title(self, title: str, db: Any = None) -> dict[str, Any]:
        """Update the Twitch channel title via PATCH /helix/channels (requires channel:manage:broadcast)."""
        from app.models import EngineSetting

        user_token = ""
        refresh_tok = ""
        if db is not None:
            row = db.get(EngineSetting, "twitch_user_access_token")
            r_row = db.get(EngineSetting, "twitch_user_refresh_token")
            user_token = row.value if row else ""
            refresh_tok = r_row.value if r_row else ""
        if not user_token:
            user_token = self.settings.twitch_access_token
        if not user_token:
            return {
                "updated": False,
                "status": "scope_required",
                "required_scope": "channel:manage:broadcast",
                "reason": "Twitch User OAuth token with channel:manage:broadcast scope required",
            }

        status = await self.get_channel_status()
        broadcaster_id = status.get("user_id")
        if not broadcaster_id:
            return {"updated": False, "status": "failed", "reason": "Unable to resolve Twitch broadcaster_id"}

        headers = {"Client-ID": self.settings.twitch_client_id, "Authorization": f"Bearer {user_token}"}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.patch(
                f"{self.BASE_URL}/channels",
                params={"broadcaster_id": str(broadcaster_id)},
                headers=headers,
                json={"title": title[:140]},
            )
            if resp.status_code == 401 and refresh_tok and self.settings.twitch_client_secret:
                refreshed = await self.refresh_user_token(refresh_tok)
                user_token = refreshed.get("access_token", "")
                if user_token and db is not None:
                    db.merge(EngineSetting(key="twitch_user_access_token", value=user_token))
                    if refreshed.get("refresh_token"):
                        db.merge(EngineSetting(key="twitch_user_refresh_token", value=refreshed["refresh_token"]))
                    db.flush()
                headers["Authorization"] = f"Bearer {user_token}"
                resp = await client.patch(
                    f"{self.BASE_URL}/channels",
                    params={"broadcaster_id": str(broadcaster_id)},
                    headers=headers,
                    json={"title": title[:140]},
                )

            if resp.status_code in (401, 403):
                return {
                    "updated": False,
                    "status": "scope_required",
                    "required_scope": "channel:manage:broadcast",
                    "reason": f"Twitch channel update rejected ({resp.status_code}): re-authorize with channel:manage:broadcast",
                }
            resp.raise_for_status()
            return {"updated": True, "status": "updated", "title": title[:140]}

    async def register_eventsub_subscription(
        self,
        event_type: str,
        broadcaster_user_id: str,
        callback_url: str,
        secret: str,
    ) -> dict[str, Any]:
        """Register a Twitch EventSub webhook subscription (e.g. stream.online, stream.offline)."""
        if not (self.settings.twitch_client_id and self.settings.twitch_client_secret):
            raise RuntimeError("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET are required")
        if not secret:
            raise RuntimeError("TWITCH_EVENTSUB_SECRET is required")

        existing = await self.list_eventsub_subscriptions()
        for sub in existing:
            cond = sub.get("condition", {})
            tr = sub.get("transport", {})
            if (
                sub.get("type") == event_type
                and cond.get("broadcaster_user_id") == broadcaster_user_id
                and tr.get("callback") == callback_url
                and sub.get("status") in ("enabled", "webhook_callback_verification_pending")
            ):
                return {"already_registered": True, "subscription": sub}

        async with httpx.AsyncClient(timeout=15.0) as client:
            headers = await self._headers()
            resp = await client.post(
                f"{self.BASE_URL}/eventsub/subscriptions",
                headers=headers,
                json={
                    "type": event_type,
                    "version": "1",
                    "condition": {"broadcaster_user_id": broadcaster_user_id},
                    "transport": {
                        "method": "webhook",
                        "callback": callback_url,
                        "secret": secret,
                    },
                },
            )
            resp.raise_for_status()
            data = resp.json().get("data", [])
            return {"already_registered": False, "subscription": data[0] if data else None}

    async def register_stream_offline_eventsub(
        self,
        broadcaster_user_id: str,
        callback_url: str,
        secret: str,
    ) -> dict[str, Any]:
        """Register stream.offline webhook subscription with Twitch EventSub."""
        return await self.register_eventsub_subscription(
            event_type="stream.offline",
            broadcaster_user_id=broadcaster_user_id,
            callback_url=callback_url,
            secret=secret,
        )
