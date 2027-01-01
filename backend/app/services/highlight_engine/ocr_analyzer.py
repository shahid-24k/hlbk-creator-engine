"""Pluggable OCR and HUD-event detector for game-agnostic screen text analysis."""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from typing import Callable

import cv2
import numpy as np

HIGH_SIGNAL_KEYWORDS = {
    "VICTORY", "WIN", "WINNER", "CHAMPION", "KILL", "ELIMINATED", "HEADSHOT",
    "CHECKMATE", "GOAL", "SCORE", "KO", "COMBO", "CLUTCH", "ACE", "PENTAKILL",
    "LEVEL UP", "NEW RECORD", "BOSS", "DEFEATED", "MULTI", "STREAK", "RAMPAGE",
}


@dataclass
class OCRTimeline:
    per_sec_scores: np.ndarray
    labels_by_sec: dict[int, str]


def _default_ocr_fn(image_bgr: np.ndarray) -> str:
    """Use pytesseract if installed & binary available; otherwise return empty string."""
    if not shutil.which("tesseract"):
        return ""
    try:
        import pytesseract  # type: ignore
        gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
        return pytesseract.image_to_string(gray, config="--psm 6") or ""
    except Exception:
        return ""


def analyze_hud_ocr(
    video_path: str,
    duration_sec: float,
    enabled: bool = True,
    ocr_fn: Callable[[np.ndarray], str] | None = None,
) -> OCRTimeline:
    """Scan HUD regions every 1s for score jumps, kill/victory text, or banner popups."""
    total_secs = max(1, int(np.ceil(duration_sec)))
    scores = np.zeros(total_secs, dtype=np.float32)
    labels: dict[int, str] = {}

    from pathlib import Path

    if not enabled:
        return OCRTimeline(per_sec_scores=scores, labels_by_sec=labels)

    vp = Path(video_path)
    if not vp.is_file() or vp.stat().st_size == 0:
        return OCRTimeline(per_sec_scores=scores, labels_by_sec=labels)

    cap = cv2.VideoCapture(str(vp), cv2.CAP_FFMPEG)
    if not cap.isOpened():
        return OCRTimeline(per_sec_scores=scores, labels_by_sec=labels)

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps)))  # 1 frame per second
    fn = ocr_fn or _default_ocr_fn

    prev_hud_edges = None
    prev_numbers: set[str] = set()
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
            h, w = frame.shape[:2]
            # Focus on top 22% (scoreboard/killfeed) and center banner (30%-55%)
            top_hud = frame[0 : int(h * 0.22), :]
            center_banner = frame[int(h * 0.30) : int(h * 0.55), int(w * 0.20) : int(w * 0.80)]
            combined_hud = np.vstack([
                cv2.resize(top_hud, (480, 90)),
                cv2.resize(center_banner, (480, 90)),
            ])

            # Visual HUD popup/text-change signal (works even without Tesseract binary)
            edges = cv2.Canny(cv2.cvtColor(combined_hud, cv2.COLOR_BGR2GRAY), 80, 180)
            hud_change = 0.0
            if prev_hud_edges is not None:
                hud_change = float(np.mean(cv2.absdiff(edges, prev_hud_edges))) / 255.0
            prev_hud_edges = edges

            text = fn(combined_hud).strip()
            keyword_score = 0.0
            matched_kw = []
            upper = text.upper()
            for kw in HIGH_SIGNAL_KEYWORDS:
                if kw in upper:
                    keyword_score += 0.5
                    matched_kw.append(kw.title())

            nums = set(re.findall(r"\b\d{2,6}\b", text))
            if nums and prev_numbers and nums != prev_numbers:
                keyword_score += 0.25
            if nums:
                prev_numbers = nums

            sec_score = min(1.0, keyword_score + min(0.45, hud_change * 2.5))
            scores[sec_idx] = sec_score
            if matched_kw:
                labels[sec_idx] = " / ".join(matched_kw[:2])
            elif text:
                labels[sec_idx] = text[:48]

        frame_idx += 1

    cap.release()
    return OCRTimeline(per_sec_scores=scores, labels_by_sec=labels)
