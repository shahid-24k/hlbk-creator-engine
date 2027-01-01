"""Intelligent 9:16 subject/motion tracking for vertical Shorts."""
from __future__ import annotations

import cv2
import numpy as np


def compute_smart_crop_x(
    video_path: str,
    start_sec: float,
    end_sec: float,
    target_aspect: float = 9.0 / 16.0,
) -> int:
    """Compute smoothed horizontal crop offset (in pixels) that tracks gameplay action."""
    from pathlib import Path

    vp = Path(video_path)
    if not vp.is_file() or vp.stat().st_size == 0:
        return 0

    cap = cv2.VideoCapture(str(vp), cv2.CAP_FFMPEG)
    if not cap.isOpened():
        return 0

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)

    crop_w = int(round(height * target_aspect))
    if crop_w >= width:
        cap.release()
        return 0

    cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, start_sec) * 1000.0)
    prev_gray = None
    centroids_x: list[float] = []
    step = max(1, int(round(fps / 3.0)))  # ~3 samples/sec
    idx = 0

    while True:
        pos_sec = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000.0
        if pos_sec > end_sec:
            break
        ret, frame = cap.read()
        if not ret:
            break
        if idx % step == 0:
            gray = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                diff = cv2.absdiff(gray, prev_gray)
                _, mask = cv2.threshold(diff, 18, 255, cv2.THRESH_BINARY)
                m = cv2.moments(mask)
                if m["m00"] > 100:
                    cx_norm = (m["m10"] / m["m00"]) / 320.0
                    centroids_x.append(cx_norm)
            prev_gray = gray
        idx += 1

    cap.release()

    if not centroids_x:
        return max(0, (width - crop_w) // 2)

    # Smooth median/mean blend to avoid erratic camera jumps
    median_norm = float(np.median(centroids_x))
    center_px = int(round(median_norm * width))
    x_offset = max(0, min(width - crop_w, center_px - crop_w // 2))
    return x_offset
