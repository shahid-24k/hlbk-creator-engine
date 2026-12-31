"""Game-agnostic audio peak and transient analyzer (no microphone required)."""
from __future__ import annotations

import subprocess
import numpy as np


def analyze_audio_peaks(video_path: str, duration_sec: float) -> np.ndarray:
    """Extract mono PCM via FFmpeg and compute normalized per-second audio excitement."""
    total_secs = max(1, int(np.ceil(duration_sec)))
    sample_rate = 16000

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
    try:
        proc = subprocess.run(cmd, capture_output=True, check=False, timeout=120)
        if proc.returncode != 0 or not proc.stdout:
            return np.zeros(total_secs, dtype=np.float32)
    except Exception:
        return np.zeros(total_secs, dtype=np.float32)

    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size == 0:
        return np.zeros(total_secs, dtype=np.float32)

    rms_per_sec = np.zeros(total_secs, dtype=np.float32)
    transient_per_sec = np.zeros(total_secs, dtype=np.float32)

    for s in range(total_secs):
        start = s * sample_rate
        end = min(samples.size, (s + 1) * sample_rate)
        if start >= samples.size:
            break
        chunk = samples[start:end]
        if chunk.size == 0:
            continue
        rms = float(np.sqrt(np.mean(chunk ** 2)))
        peak = float(np.max(np.abs(chunk)))
        rms_per_sec[s] = rms
        transient_per_sec[s] = max(0.0, peak - rms)

    # Combine sustained loudness + sudden sound transients
    combined = (0.65 * rms_per_sec) + (0.35 * transient_per_sec)
    # Emphasize spikes above baseline median
    baseline = float(np.median(combined))
    delta = np.maximum(0.0, combined - baseline * 0.85)
    max_val = float(np.max(delta))
    if max_val > 1e-6:
        return np.clip(delta / max_val, 0.0, 1.0)
    return np.zeros(total_secs, dtype=np.float32)
