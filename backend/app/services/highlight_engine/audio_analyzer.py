"""Game-agnostic audio peak and transient analyzer (streaming O(1) memory, no mic required)."""
from __future__ import annotations

import subprocess
import tempfile
import threading
import numpy as np


def analyze_audio_peaks(
    video_path: str,
    duration_sec: float,
    stall_timeout_sec: float = 30.0,
) -> np.ndarray:
    """Stream mono PCM in 1s chunks via FFmpeg pipe with per-chunk stall timeout."""
    total_secs = max(1, int(np.ceil(duration_sec)))
    sample_rate = 16000
    chunk_bytes = sample_rate * 2  # 16-bit mono = 32,000 bytes/sec

    cmd = [
        "ffmpeg",
        "-v", "error",
        "-i", video_path,
        "-vn",
        "-ac", "1",
        "-ar", str(sample_rate),
        "-f", "s16le",
        "pipe:1",
    ]
    rms_list: list[float] = []
    transient_list: list[float] = []

    # Use a temporary file for stderr so FFmpeg can never block on a full OS stderr pipe
    with tempfile.TemporaryFile(mode="w+b") as stderr_file:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=stderr_file)
        stalled = threading.Event()

        def _on_stall() -> None:
            stalled.set()
            try:
                proc.kill()
            except Exception:
                pass

        try:
            assert proc.stdout is not None
            while len(rms_list) < total_secs + 60:
                timer = threading.Timer(stall_timeout_sec, _on_stall)
                timer.daemon = True
                timer.start()
                try:
                    raw = proc.stdout.read(chunk_bytes)
                finally:
                    timer.cancel()

                if stalled.is_set():
                    raise TimeoutError(f"FFmpeg audio extraction stalled for >{stall_timeout_sec}s")
                if not raw:
                    break
                usable = len(raw) - (len(raw) % 2)
                if usable <= 0:
                    break
                chunk = np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(chunk ** 2)))
                peak = float(np.max(np.abs(chunk)))
                rms_list.append(rms)
                transient_list.append(max(0.0, peak - rms))
            proc.stdout.close()
            rc = proc.wait(timeout=30)
        except Exception:
            proc.kill()
            proc.wait()
            raise

        if rc != 0:
            stderr_file.seek(0)
            err_msg = stderr_file.read().decode("utf-8", errors="replace").strip()
            if "does not contain any stream" in err_msg:
                return np.zeros(total_secs, dtype=np.float32)
            raise RuntimeError(f"FFmpeg audio extraction failed (exit {rc}): {err_msg[-400:]}")

    if not rms_list:
        return np.zeros(total_secs, dtype=np.float32)

    rms_per_sec = np.array(rms_list[:total_secs], dtype=np.float32)
    transient_per_sec = np.array(transient_list[:total_secs], dtype=np.float32)
    if rms_per_sec.size < total_secs:
        pad = total_secs - rms_per_sec.size
        rms_per_sec = np.pad(rms_per_sec, (0, pad))
        transient_per_sec = np.pad(transient_per_sec, (0, pad))

    combined = (0.65 * rms_per_sec) + (0.35 * transient_per_sec)
    baseline = float(np.median(combined))
    delta = np.maximum(0.0, combined - baseline * 0.85)
    max_val = float(np.max(delta))
    if max_val > 1e-6:
        return np.clip(delta / max_val, 0.0, 1.0)
    return np.zeros(total_secs, dtype=np.float32)
