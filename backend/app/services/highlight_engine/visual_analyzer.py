"""Game-agnostic visual intensity, flash, and scene-cut analyzer using OpenCV."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


@dataclass
class VisualTimeline:
    duration_sec: float
    fps: float
    resolution: str
    per_sec_scores: np.ndarray  # normalized [0, 1]
    scene_cuts: list[float]


def analyze_visual_intensity(video_path: str, sample_fps: float = 2.0) -> VisualTimeline:
    """Analyze motion energy, luminance/color flashes, and scene cuts per second."""
    vp = Path(video_path)
    if not vp.is_file() or vp.stat().st_size == 0:
        raise ValueError(f"Video file missing or empty: {video_path}")

    # Force CAP_FFMPEG so OpenCV never falls back to CAP_IMAGES (icvExtractPattern)
    cap = cv2.VideoCapture(str(vp), cv2.CAP_FFMPEG)
    if not cap.isOpened():
        raise ValueError(f"Unable to open video file with FFmpeg backend: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
    duration_sec = frame_count / fps if frame_count > 0 and fps > 0 else 0.0

    step = max(1, int(round(fps / sample_fps)))
    total_secs = max(1, int(np.ceil(duration_sec)))
    raw_scores = np.zeros(total_secs, dtype=np.float32)
    counts = np.zeros(total_secs, dtype=np.float32)
    scene_cuts: list[float] = []

    prev_gray = None
    prev_hist = None
    frame_idx = 0

    while True:
        if not cap.grab():
            break

        if frame_idx % step == 0:
            ret, frame = cap.retrieve()
            if not ret or frame is None:
                frame_idx += 1
                continue
            sec_idx = min(total_secs - 1, int(frame_idx / fps))
            small = cv2.resize(frame, (320, 180))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
            hist = cv2.calcHist([hsv], [0, 1], None, [16, 16], [0, 180, 0, 256])
            cv2.normalize(hist, hist)

            score = 0.0
            if prev_gray is not None:
                diff = cv2.absdiff(gray, prev_gray)
                motion_energy = float(np.mean(diff)) / 255.0
                flash_energy = abs(float(np.mean(gray)) - float(np.mean(prev_gray))) / 255.0

                hist_corr = cv2.compareHist(prev_hist, hist, cv2.HISTCMP_CORREL) if prev_hist is not None else 1.0
                cut_score = max(0.0, 1.0 - float(hist_corr))
                if cut_score > 0.35:
                    scene_cuts.append(round(frame_idx / fps, 2))

                score = (0.65 * motion_energy * 4.0) + (0.20 * flash_energy * 5.0) + (0.15 * cut_score)

            raw_scores[sec_idx] += score
            counts[sec_idx] += 1.0
            prev_gray = gray
            prev_hist = hist

        frame_idx += 1

    cap.release()

    if duration_sec <= 0 and frame_idx > 0:
        duration_sec = frame_idx / fps

    per_sec = np.divide(raw_scores, np.maximum(counts, 1.0))
    max_val = float(np.max(per_sec)) if per_sec.size > 0 else 0.0
    if max_val > 1e-6:
        per_sec = np.clip(per_sec / max_val, 0.0, 1.0)

    return VisualTimeline(
        duration_sec=round(duration_sec, 2),
        fps=round(fps, 2),
        resolution=f"{width}x{height}",
        per_sec_scores=per_sec,
        scene_cuts=scene_cuts,
    )
