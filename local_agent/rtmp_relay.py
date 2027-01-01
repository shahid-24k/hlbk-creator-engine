"""Local FFmpeg single-ingest RTMP relay for simultaneous Twitch + YouTube streaming."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
load_dotenv(ROOT / ".env")

from app.services.logging_service import sanitize_text  # noqa: E402
from app.services.streaming.multistream import MultistreamManager  # noqa: E402


def main() -> None:
    mgr = MultistreamManager()
    raw_ingest = os.getenv("RTMP_INGEST_URL", "rtmp://127.0.0.1:1935/live/hlbk_stream")
    # Force IPv4 loopback on Windows 11 so FFmpeg binds 127.0.0.1:1935 (not IPv6 ::1 only)
    ingest_url = raw_ingest.replace("rtmp://localhost:", "rtmp://127.0.0.1:")

    cmd = mgr.build_ffmpeg_tee_command(input_rtmp=ingest_url)
    if not cmd:
        print("[HLBK RTMP Relay] Neither TWITCH_STREAM_KEY nor YOUTUBE_STREAM_KEY is set. Exiting.")
        return

    # Remove -rw_timeout for passive -listen 1 server mode so FFmpeg waits indefinitely for OBS
    filtered = []
    skip_next = False
    for arg in cmd[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg == "-rw_timeout":
            skip_next = True
            continue
        filtered.append(arg)

    listen_cmd = ["ffmpeg", "-listen", "1", *filtered]
    log_file = ROOT / "data" / "logs" / "rtmp_relay.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)

    print(f"[HLBK RTMP Relay] Listening on {ingest_url} (single upload -> Twitch + YouTube)...")
    while True:
        proc = subprocess.run(listen_cmd, capture_output=True, text=True, check=False)
        tail = sanitize_text((proc.stderr or "")[-600:])
        with log_file.open("a", encoding="utf-8") as f:
            f.write(f"\n--- relay exit={proc.returncode} ---\n{tail}\n")
        print(f"[HLBK RTMP Relay] Stream ended (exit={proc.returncode}). Re-arming listener in 2s...")
        time.sleep(2.0)


if __name__ == "__main__":
    main()
