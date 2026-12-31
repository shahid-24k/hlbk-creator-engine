"""Context-aware multi-signal highlight fusion engine."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from app.config import get_settings
from app.services.highlight_engine.audio_analyzer import analyze_audio_peaks
from app.services.highlight_engine.ocr_analyzer import analyze_hud_ocr
from app.services.highlight_engine.plugins import plugin_registry
from app.services.highlight_engine.visual_analyzer import analyze_visual_intensity


@dataclass
class DetectedHighlight:
    start_sec: float
    end_sec: float
    peak_sec: float
    score: float
    visual_score: float
    audio_score: float
    ocr_score: float
    event_label: str
    ocr_text: str


@dataclass
class AnalysisResult:
    duration_sec: float
    fps: float
    resolution: str
    highlights: list[DetectedHighlight]


def _classify_moment(v: float, a: float, o: float, ocr_label: str) -> str:
    if ocr_label:
        return ocr_label
    if v >= 0.7 and a >= 0.65:
        return "Peak Action & Audio Surge"
    if v >= 0.7:
        return "High-Intensity Gameplay"
    if a >= 0.7:
        return "Explosive Audio Moment"
    if o >= 0.5:
        return "Score / HUD Event"
    return "Key Gameplay Sequence"


def detect_highlights(
    video_path: str,
    game_title: str = "Unknown Game",
    min_score: float | None = None,
    max_highlights: int = 8,
) -> AnalysisResult:
    """Run full universal highlight detection without requiring mic or game-specific code."""
    settings = get_settings()
    threshold = min_score if min_score is not None else settings.highlight_min_score

    visual = analyze_visual_intensity(video_path)
    audio = analyze_audio_peaks(video_path, visual.duration_sec)
    ocr = analyze_hud_ocr(video_path, visual.duration_sec, enabled=settings.ocr_enabled)

    n = min(len(visual.per_sec_scores), len(audio), len(ocr.per_sec_scores))
    if n == 0:
        return AnalysisResult(
            duration_sec=visual.duration_sec,
            fps=visual.fps,
            resolution=visual.resolution,
            highlights=[],
        )

    v_arr = visual.per_sec_scores[:n]
    a_arr = audio[:n]
    o_arr = ocr.per_sec_scores[:n]

    has_audio = bool(np.max(a_arr) > 0.05)
    has_ocr = bool(np.max(o_arr) > 0.05)

    base_weights = {
        "visual": 0.45 if (has_audio and has_ocr) else (0.55 if has_audio else 0.80),
        "audio": 0.35 if (has_audio and has_ocr) else (0.45 if has_audio else 0.0),
        "ocr": 0.20 if has_ocr else 0.0,
    }
    plugin = plugin_registry.resolve(game_title)
    weights = plugin.adjust_weights(base_weights)
    w_sum = sum(weights.values()) or 1.0

    fused = (
        weights["visual"] * v_arr
        + weights["audio"] * a_arr
        + weights["ocr"] * o_arr
    ) / w_sum

    # 1. Temporal smoothing (3s kernel) so isolated 1s flashes/noises don't beat sustained action
    if n >= 3:
        kernel = np.array([0.25, 0.50, 0.25], dtype=np.float32)
        fused = np.convolve(fused, kernel, mode="same")

    # 2. Rolling baseline contrast (15s window) so continuous high-motion games only peak on real spikes
    if n >= 8:
        win = min(15, n)
        half = win // 2
        baseline = np.array(
            [float(np.median(fused[max(0, i - half) : min(n, i + half + 1)])) for i in range(n)],
            dtype=np.float32,
        )
        fused = np.maximum(0.0, fused - baseline * 0.75)

    # 3. Multi-signal coincidence bonus when >= 2 modalities spike within +-2s
    for i in range(n):
        lo, hi = max(0, i - 2), min(n, i + 3)
        active_signals = int(np.max(v_arr[lo:hi]) >= 0.45) + int(np.max(a_arr[lo:hi]) >= 0.45) + int(np.max(o_arr[lo:hi]) >= 0.40)
        if active_signals >= 2:
            fused[i] += 0.20

    # Normalize fused curve so relative peaks stand out cleanly across any game
    max_fused = float(np.max(fused))
    if max_fused > 1e-6:
        fused = np.clip(fused / max_fused, 0.0, 1.0)

    # Non-maximum suppression across seconds
    candidate_secs = np.argsort(-fused)
    selected_peaks: list[int] = []
    min_gap = max(8, int(settings.highlight_min_duration_sec))

    for sec in candidate_secs:
        sec_int = int(sec)
        if fused[sec_int] < threshold:
            break
        if any(abs(sec_int - p) < min_gap for p in selected_peaks):
            continue
        selected_peaks.append(sec_int)
        if len(selected_peaks) >= max_highlights:
            break

    # Fallback: if video is short/uniform and nothing crossed threshold, take top peak if > 0.25
    if not selected_peaks and len(fused) > 0 and float(np.max(fused)) >= 0.25:
        selected_peaks.append(int(np.argmax(fused)))

    selected_peaks.sort()
    highlights: list[DetectedHighlight] = []

    for peak in selected_peaks:
        start_sec = max(0.0, peak - settings.highlight_pre_roll_sec)
        end_sec = min(visual.duration_sec, peak + settings.highlight_post_roll_sec)

        # Ensure minimum clip length when video allows
        dur = end_sec - start_sec
        if dur < settings.highlight_min_duration_sec and visual.duration_sec >= settings.highlight_min_duration_sec:
            deficit = settings.highlight_min_duration_sec - dur
            start_sec = max(0.0, start_sec - deficit / 2.0)
            end_sec = min(visual.duration_sec, start_sec + settings.highlight_min_duration_sec)
        if end_sec - start_sec > settings.highlight_max_duration_sec:
            end_sec = start_sec + settings.highlight_max_duration_sec

        # Snap start to nearby scene cut if within 2 seconds
        for cut in visual.scene_cuts:
            if abs(cut - start_sec) <= 2.0 and cut < peak:
                start_sec = cut
                break

        ocr_label = ""
        for offset in range(-2, 3):
            if (peak + offset) in ocr.labels_by_sec:
                ocr_label = ocr.labels_by_sec[peak + offset]
                break

        v_s = round(float(v_arr[peak]), 3)
        a_s = round(float(a_arr[peak]), 3)
        o_s = round(float(o_arr[peak]), 3)
        label = _classify_moment(v_s, a_s, o_s, ocr_label)

        highlights.append(
            DetectedHighlight(
                start_sec=round(start_sec, 2),
                end_sec=round(end_sec, 2),
                peak_sec=float(peak),
                score=round(float(fused[peak]), 3),
                visual_score=v_s,
                audio_score=a_s,
                ocr_score=o_s,
                event_label=label,
                ocr_text=ocr_label,
            )
        )

    return AnalysisResult(
        duration_sec=visual.duration_sec,
        fps=visual.fps,
        resolution=visual.resolution,
        highlights=highlights,
    )
