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

from app.services.streaming.multistream import MultistreamManager  # noqa: E402


def main() -> None:
    mgr = MultistreamManager()
    cmd = mgr.build_ffmpeg_tee_command(input_rtmp=os.getenv("RTMP_INGEST_URL", "rtmp://127.0.0.1:1935/live/hlbk_stream"))
    if not cmd:
        print("[HLBK RTMP Relay] Neither TWITCH_STREAM_KEY nor YOUTUBE_STREAM_KEY is set. Exiting.")
        return

    # Replace input flag with RTMP listen mode so OBS can push directly to localhost:1935
    listen_cmd = ["ffmpeg", "-listen", "1", *cmd[1:]]
    print("[HLBK RTMP Relay] Listening for OBS RTMP ingest (single upload -> Twitch + YouTube)...")
    while True:
        proc = subprocess.run(listen_cmd, check=False)
        print(f"[HLBK RTMP Relay] Stream ended (exit={proc.returncode}). Re-arming listener in 2s...")
        time.sleep(2.0)


if __name__ == "__main__":
    main()
