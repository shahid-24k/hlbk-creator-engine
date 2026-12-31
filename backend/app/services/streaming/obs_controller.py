"""OBS WebSocket v5 controller with reconnect & health telemetry."""
from __future__ import annotations

import base64
import hashlib
import json
import uuid
from dataclasses import dataclass, asdict
from typing import Any

import websockets

from app.config import get_settings


@dataclass
class OBSStreamHealth:
    connected: bool
    streaming: bool
    reconnecting: bool
    fps: float
    bitrate_kbps: int
    dropped_frames: int
    total_frames: int
    dropped_pct: float
    duration_sec: int
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OBSController:
    """Async client for OBS Studio WebSocket v5."""

    def __init__(self, ws_url: str | None = None, password: str | None = None):
        settings = get_settings()
        self.ws_url = ws_url or settings.obs_ws_url
        self.password = password if password is not None else settings.obs_ws_password

    def _compute_auth(self, salt: str, challenge: str) -> str:
        secret = base64.b64encode(
            hashlib.sha256((self.password + salt).encode("utf-8")).digest()
        ).decode("utf-8")
        return base64.b64encode(
            hashlib.sha256((secret + challenge).encode("utf-8")).digest()
        ).decode("utf-8")

    async def _request(self, request_type: str, request_data: dict[str, Any] | None = None) -> dict[str, Any]:
        async with websockets.connect(self.ws_url, open_timeout=2.5, close_timeout=2.0) as ws:
            hello = json.loads(await ws.recv())
            auth_data = hello.get("d", {}).get("authentication")
            identify_payload: dict[str, Any] = {"op": 1, "d": {"rpcVersion": 1}}
            if auth_data and self.password:
                identify_payload["d"]["authentication"] = self._compute_auth(
                    auth_data["salt"], auth_data["challenge"]
                )
            await ws.send(json.dumps(identify_payload))
            identified = json.loads(await ws.recv())
            if identified.get("op") != 2:
                raise RuntimeError("OBS WebSocket authentication failed")

            req_id = str(uuid.uuid4())
            await ws.send(
                json.dumps(
                    {
                        "op": 6,
                        "d": {
                            "requestType": request_type,
                            "requestId": req_id,
                            "requestData": request_data or {},
                        },
                    }
                )
            )
            while True:
                msg = json.loads(await ws.recv())
                if msg.get("op") == 7 and msg.get("d", {}).get("requestId") == req_id:
                    status = msg["d"].get("requestStatus", {})
                    if not status.get("result"):
                        raise RuntimeError(status.get("comment", "OBS request failed"))
                    return msg["d"].get("responseData", {})

    async def get_health(self) -> OBSStreamHealth:
        """Query OBS stream status and dropped frame metrics."""
        try:
            status = await self._request("GetStreamStatus")
            stats = await self._request("GetStats")
            skipped = int(status.get("outputSkippedFrames", 0))
            total = int(status.get("outputTotalFrames", 0))
            dropped_pct = round((skipped / total) * 100, 2) if total > 0 else 0.0
            dur_ms = int(status.get("outputDuration", 0))
            dur_sec = max(1, dur_ms // 1000)
            active = bool(status.get("outputActive", False))
            bitrate_kbps = int((int(status.get("outputBytes", 0)) * 8) / 1000 / dur_sec) if active and dur_ms > 0 else 0
            return OBSStreamHealth(
                connected=True,
                streaming=active,
                reconnecting=bool(status.get("outputReconnecting", False)),
                fps=round(float(stats.get("activeFps", 0.0)), 1),
                bitrate_kbps=bitrate_kbps,
                dropped_frames=skipped,
                total_frames=total,
                dropped_pct=dropped_pct,
                duration_sec=dur_ms // 1000,
            )
        except Exception as exc:
            return OBSStreamHealth(
                connected=False,
                streaming=False,
                reconnecting=False,
                fps=0.0,
                bitrate_kbps=0,
                dropped_frames=0,
                total_frames=0,
                dropped_pct=0.0,
                duration_sec=0,
                error=str(exc),
            )

    async def start_stream(self) -> dict[str, Any]:
        return await self._request("StartStream")

    async def stop_stream(self) -> dict[str, Any]:
        return await self._request("StopStream")

    async def configure_single_rtmp_ingest(self, rtmp_server: str, stream_key: str) -> dict[str, Any]:
        """Point OBS to the single cloud/local RTMP relay so laptop uploads only once."""
        return await self._request(
            "SetStreamServiceSettings",
            {
                "streamServiceType": "rtmp_custom",
                "streamServiceSettings": {
                    "server": rtmp_server,
                    "key": stream_key,
                    "use_auth": False,
                },
            },
        )
