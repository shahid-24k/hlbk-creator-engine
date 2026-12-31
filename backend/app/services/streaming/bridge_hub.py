"""Secure outbound OBS Bridge hub for cloud-to-local OBS communication."""
from __future__ import annotations

import asyncio
import hmac
import time
import uuid
from typing import Any

from fastapi import WebSocket

from app.config import get_settings
from app.services.streaming.obs_controller import OBSController, OBSStreamHealth


class OBSBridgeHub:
    """Manages the active outbound WebSocket connection from the local Windows 11 OBS agent."""

    def __init__(self) -> None:
        self._ws: WebSocket | None = None
        self._last_heartbeat_ts: float = 0.0
        self._latest_health: dict[str, Any] | None = None
        self._pending_commands: dict[str, asyncio.Future] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def verify_token(provided: str | None) -> bool:
        expected = get_settings().obs_bridge_token
        if not expected or not provided:
            return False
        return hmac.compare_digest(provided, expected)

    def is_bridge_online(self) -> bool:
        if self._ws is None or self._last_heartbeat_ts <= 0:
            return False
        stale_sec = get_settings().obs_bridge_stale_sec
        return (time.time() - self._last_heartbeat_ts) <= stale_sec

    async def register(self, ws: WebSocket) -> None:
        async with self._lock:
            self._ws = ws
            self._last_heartbeat_ts = time.time()

    async def unregister(self, ws: WebSocket) -> None:
        async with self._lock:
            if self._ws is ws:
                self._ws = None
                self._latest_health = None
                self._last_heartbeat_ts = 0.0
                for fut in self._pending_commands.values():
                    if not fut.done():
                        fut.set_exception(RuntimeError("OBS bridge disconnected"))
                self._pending_commands.clear()

    def update_heartbeat(self, health_payload: dict[str, Any]) -> None:
        self._last_heartbeat_ts = time.time()
        self._latest_health = dict(health_payload)

    def resolve_command(self, request_id: str, payload: dict[str, Any]) -> None:
        fut = self._pending_commands.pop(request_id, None)
        if fut and not fut.done():
            fut.set_result(payload)

    def get_bridge_health(self) -> OBSStreamHealth | None:
        if not self.is_bridge_online() or not self._latest_health:
            return None
        h = self._latest_health
        return OBSStreamHealth(
            connected=bool(h.get("connected", False)),
            streaming=bool(h.get("streaming", False)),
            reconnecting=bool(h.get("reconnecting", False)),
            fps=float(h.get("fps", 0.0)),
            bitrate_kbps=int(h.get("bitrate_kbps", 0)),
            dropped_frames=int(h.get("dropped_frames", 0)),
            total_frames=int(h.get("total_frames", 0)),
            dropped_pct=float(h.get("dropped_pct", 0.0)),
            duration_sec=int(h.get("duration_sec", 0)),
            error=h.get("error"),
        )

    async def send_command(self, action: str, data: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any]:
        if not self.is_bridge_online() or self._ws is None:
            raise RuntimeError("Local OBS bridge is not connected")
        req_id = str(uuid.uuid4())
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_commands[req_id] = fut
        try:
            await self._ws.send_json({"type": "command", "request_id": req_id, "action": action, "data": data or {}})
            resp = await asyncio.wait_for(fut, timeout=timeout)
            if not resp.get("ok"):
                raise RuntimeError(resp.get("error", "OBS command failed"))
            return resp.get("data", {})
        finally:
            self._pending_commands.pop(req_id, None)


obs_bridge_hub = OBSBridgeHub()


async def get_effective_obs_health() -> dict[str, Any]:
    """Return live OBS health via cloud bridge if online, else direct local OBSController."""
    bridge_health = obs_bridge_hub.get_bridge_health()
    if bridge_health is not None:
        data = bridge_health.to_dict()
        data["bridge_connected"] = True
        data["mode"] = "bridge"
        return data

    local_health = await OBSController().get_health()
    data = local_health.to_dict()
    data["bridge_connected"] = False
    data["mode"] = "direct" if local_health.connected else "offline"
    return data


async def dispatch_obs_command(action: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send an OBS command via the active bridge, or direct local OBSController if available."""
    if obs_bridge_hub.is_bridge_online():
        return await obs_bridge_hub.send_command(action, data)

    obs = OBSController()
    if action == "start_stream":
        return await obs.start_stream()
    if action == "stop_stream":
        return await obs.stop_stream()
    if action == "configure_rtmp":
        return await obs.configure_single_rtmp_ingest(
            rtmp_server=str((data or {}).get("server", "")),
            stream_key=str((data or {}).get("key", "")),
        )
    raise ValueError(f"Unsupported OBS action: {action}")
