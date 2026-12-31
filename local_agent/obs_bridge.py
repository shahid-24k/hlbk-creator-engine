"""Windows 11 Outbound OBS Bridge Agent for HLBK Creator Engine.

Connects outbound over TLS (WSS) to the Render backend so OBS WebSocket v5
(ws://127.0.0.1:4455) is NEVER exposed publicly.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from pathlib import Path
from typing import Any

import websockets
from dotenv import load_dotenv

# Add backend/ to sys.path to reuse OBSController safely without duplication
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
load_dotenv(ROOT / ".env")

from app.services.streaming.obs_controller import OBSController  # noqa: E402

_RUNNING = True


def _stop_signal(_sig, _frame) -> None:
    global _RUNNING
    _RUNNING = False


async def handle_cloud_command(obs: OBSController, msg: dict[str, Any], dev_safe_mode: bool) -> dict[str, Any]:
    """Execute a command forwarded from Render over the outbound bridge."""
    req_id = str(msg.get("request_id", ""))
    action = str(msg.get("action", ""))
    data = msg.get("data") or {}

    try:
        if action == "start_stream":
            if dev_safe_mode:
                raise RuntimeError("Blocked by DEV_SAFE_MODE=true (set DEV_SAFE_MODE=false to allow live streaming)")
            res = await obs.start_stream()
            return {"type": "command_result", "request_id": req_id, "ok": True, "data": res}
        if action == "stop_stream":
            res = await obs.stop_stream()
            return {"type": "command_result", "request_id": req_id, "ok": True, "data": res}
        if action == "configure_rtmp":
            res = await obs.configure_single_rtmp_ingest(
                rtmp_server=str(data.get("server", "")),
                stream_key=str(data.get("key", "")),
            )
            return {"type": "command_result", "request_id": req_id, "ok": True, "data": res}
        raise ValueError(f"Unknown action: {action}")
    except Exception as exc:
        return {"type": "command_result", "request_id": req_id, "ok": False, "error": str(exc)}


async def run_bridge_once(
    backend_ws_url: str,
    bridge_token: str,
    obs: OBSController,
    dev_safe_mode: bool = True,
    heartbeat_interval: float = 5.0,
) -> None:
    """Maintain one authenticated outbound WebSocket session with heartbeats + command handling."""
    headers = {"Authorization": f"Bearer {bridge_token}"}
    async with websockets.connect(
        backend_ws_url,
        additional_headers=headers,
        open_timeout=10.0,
        ping_interval=20.0,
        ping_timeout=20.0,
    ) as ws:
        print("[HLBK OBS Bridge] Connected to cloud backend.")

        async def _heartbeat_loop() -> None:
            while _RUNNING:
                health = await obs.get_health()
                await ws.send(json.dumps({"type": "heartbeat", "obs": health.to_dict()}))
                await asyncio.sleep(heartbeat_interval)

        async def _recv_loop() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "command":
                    result = await handle_cloud_command(obs, msg, dev_safe_mode=dev_safe_mode)
                    await ws.send(json.dumps(result))

        hb_task = asyncio.create_task(_heartbeat_loop())
        rx_task = asyncio.create_task(_recv_loop())
        done, pending = await asyncio.wait({hb_task, rx_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc:
                raise exc


async def main() -> None:
    signal.signal(signal.SIGINT, _stop_signal)
    signal.signal(signal.SIGTERM, _stop_signal)

    backend_ws_url = os.getenv(
        "HLBK_BACKEND_WS_URL",
        "wss://hlbk-creator-engine-api.onrender.com/api/ws/obs-bridge",
    )
    bridge_token = os.getenv("OBS_BRIDGE_TOKEN", "")
    obs_ws_url = os.getenv("OBS_WS_URL", "ws://127.0.0.1:4455")
    obs_ws_password = os.getenv("OBS_WS_PASSWORD", "")
    dev_safe_mode = os.getenv("DEV_SAFE_MODE", "true").lower() == "true"

    if not bridge_token:
        print("[HLBK OBS Bridge] ERROR: OBS_BRIDGE_TOKEN is not set in .env")
        sys.exit(1)

    obs = OBSController(ws_url=obs_ws_url, password=obs_ws_password)
    backoff = 2.0

    print(f"[HLBK OBS Bridge] Starting (OBS={obs_ws_url}, safe_mode={dev_safe_mode})")
    while _RUNNING:
        try:
            await run_bridge_once(backend_ws_url, bridge_token, obs, dev_safe_mode=dev_safe_mode)
            backoff = 2.0
        except Exception as exc:
            print(f"[HLBK OBS Bridge] Connection dropped ({type(exc).__name__}). Reconnecting in {backoff:.0f}s...")
            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2.0)


if __name__ == "__main__":
    asyncio.run(main())
