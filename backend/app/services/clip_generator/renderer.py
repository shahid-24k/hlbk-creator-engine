"""FFmpeg + Pillow renderer for branded 9:16 Shorts and 16:9 compilations."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from app.config import get_settings
from app.services.clip_generator.smart_crop import compute_smart_crop_x


def compute_content_hash(source_path: str, start_sec: float, end_sec: float, format_type: str) -> str:
    raw = f"{Path(source_path).name}|{round(start_sec, 1)}|{round(end_sec, 1)}|{format_type}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def create_short_overlay_png(
    out_png: Path,
    event_label: str,
    game_title: str,
    width: int = 720,
    height: int = 1280,
) -> Path:
    """Create a clean, restrained dark-glass branding overlay with mandatory Twitch CTA."""
    settings = get_settings()
    sx = width / 1080.0
    sy = height / 1920.0
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    font_brand = _load_font(max(16, int(34 * sx)))
    font_cta = _load_font(max(18, int(36 * sx)))
    font_label = _load_font(max(16, int(32 * sx)))
    font_sub = _load_font(max(12, int(24 * sx)))

    # Top-left HLBK_24K watermark badge
    draw.rounded_rectangle(
        [(int(44 * sx), int(52 * sy)), (int(280 * sx), int(114 * sy))],
        radius=max(8, int(14 * sx)),
        fill=(12, 14, 20, 185),
        outline=(145, 70, 255, 220),
        width=2,
    )
    draw.text((int(68 * sx), int(66 * sy)), settings.brand_watermark, font=font_brand, fill=(248, 250, 252, 245))

    # Top-right subtle game tag
    game_tag = (game_title or "GAMEPLAY").upper()[:22]
    draw.rounded_rectangle(
        [(width - int(420 * sx), int(52 * sy)), (width - int(44 * sx), int(114 * sy))],
        radius=max(8, int(14 * sx)),
        fill=(12, 14, 20, 170),
        outline=(255, 255, 255, 45),
        width=1,
    )
    draw.text((width - int(398 * sx), int(70 * sy)), game_tag, font=font_sub, fill=(203, 213, 225, 235))

    # Contextual event caption (clean, no childish templates)
    if event_label:
        label_txt = event_label.upper()[:34]
        draw.rounded_rectangle(
            [(int(70 * sx), height - int(335 * sy)), (width - int(70 * sx), height - int(255 * sy))],
            radius=max(8, int(16 * sx)),
            fill=(12, 14, 20, 195),
            outline=(255, 255, 255, 55),
            width=1,
        )
        draw.text((int(100 * sx), height - int(314 * sy)), label_txt, font=font_label, fill=(255, 255, 255, 245))

    # Mandatory Twitch CTA pill: LIVE ON TWITCH: hlbk_24k
    cta_text = settings.mandatory_short_cta
    draw.rounded_rectangle(
        [(int(70 * sx), height - int(230 * sy)), (width - int(70 * sx), height - int(142 * sy))],
        radius=max(10, int(20 * sx)),
        fill=(100, 65, 165, 230),
        outline=(192, 132, 252, 245),
        width=2,
    )
    draw.text((int(135 * sx), height - int(207 * sy)), cta_text, font=font_cta, fill=(255, 255, 255, 255))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, "PNG")
    return out_png


def render_short_9_16(
    source_path: str,
    start_sec: float,
    end_sec: float,
    output_path: str,
    thumbnail_path: str,
    event_label: str,
    game_title: str,
) -> dict[str, Any]:
    """Render a vertical Short (default 720x1280@30fps for 512MB cloud RAM) with HUD-safe layout."""
    settings = get_settings()
    w, h, fps = settings.short_width, settings.short_height, settings.render_fps
    bg_w, bg_h = max(72, w // 8), max(128, h // 8)
    y_shift = max(12, int(30 * (h / 1920.0)))

    duration = max(1.0, end_sec - start_sec)
    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    thumb_file = Path(thumbnail_path)
    thumb_file.parent.mkdir(parents=True, exist_ok=True)

    overlay_png = Path(settings.temp_dir) / f"overlay_{out_file.stem}.png"
    create_short_overlay_png(overlay_png, event_label=event_label, game_title=game_title, width=w, height=h)

    fade_out_st = max(0.3, duration - 0.3)
    # HUD-safe 9:16 layout: preserves 100% of 16:9 gameplay width centered over a darkened
    # blurred ambient canvas so minimaps, health bars, and killfeeds are never cut off.
    filter_complex = (
        f"[0:v]fps={fps},split=2[vbg][vfg];"
        f"[vbg]scale={bg_w}:{bg_h}:force_original_aspect_ratio=increase,crop={bg_w}:{bg_h},boxblur=4:1,eq=brightness=-0.24,scale={w}:{h}:flags=bilinear[bg];"
        f"[vfg]scale={w}:-2:flags=lanczos[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2-{y_shift}[comp];"
        f"[1:v]format=rgba[ov];"
        f"[comp][ov]overlay=0:0:format=auto,fade=t=in:st=0:d=0.25,fade=t=out:st={fade_out_st:.2f}:d=0.25[vout]"
    )

    tmp_out = out_file.with_suffix(".tmp.mp4")
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{start_sec:.2f}",
        "-t", f"{duration:.2f}",
        "-i", source_path,
        "-i", str(overlay_png),
        "-filter_complex", filter_complex,
        "-map", "[vout]",
        "-map", "0:a?",
        "-af", "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-c:v", "libx264",
        "-preset", settings.ffmpeg_preset,
        "-crf", "22",
        "-pix_fmt", "yuv420p",
        "-threads", str(settings.ffmpeg_threads),
        "-x264-params", "rc-lookahead=10:ref=1",
        "-c:a", "aac",
        "-b:a", "128k",
        "-movflags", "+faststart",
        str(tmp_out),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
    overlay_png.unlink(missing_ok=True)
    if proc.returncode != 0 or not tmp_out.exists() or tmp_out.stat().st_size == 0:
        tmp_out.unlink(missing_ok=True)
        raise RuntimeError(f"FFmpeg Short render failed: {proc.stderr[-500:]}")
    tmp_out.replace(out_file)

    # Generate thumbnail at midpoint
    mid = max(0.2, duration / 2.0)
    thumb_cmd = [
        "ffmpeg", "-y",
        "-ss", f"{mid:.2f}",
        "-i", str(out_file),
        "-frames:v", "1",
        "-q:v", "3",
        str(thumb_file),
    ]
    subprocess.run(thumb_cmd, capture_output=True, check=False, timeout=30)

    return {
        "file_path": str(out_file),
        "thumbnail_path": str(thumb_file) if thumb_file.exists() else "",
        "duration_sec": round(duration, 2),
        "file_size_bytes": out_file.stat().st_size if out_file.exists() else 0,
    }


def render_compilation_16_9(
    source_path: str,
    segments: list[tuple[float, float]],
    output_path: str,
    thumbnail_path: str,
) -> dict[str, Any]:
    """Render an optional 16:9 highlight compilation from multiple highlight windows."""
    settings = get_settings()
    if not segments:
        raise ValueError("No segments provided for 16:9 compilation")

    out_file = Path(output_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)
    thumb_file = Path(thumbnail_path)
    thumb_file.parent.mkdir(parents=True, exist_ok=True)

    part_files: list[Path] = []
    concat_list = Path(settings.temp_dir) / f"concat_{out_file.stem}.txt"

    cw, ch, fps = settings.comp_width, settings.comp_height, settings.render_fps
    for idx, (s, e) in enumerate(segments):
        dur = max(1.0, e - s)
        part = Path(settings.temp_dir) / f"{out_file.stem}_part_{idx}.mp4"
        cmd = [
            "ffmpeg", "-y",
            "-ss", f"{s:.2f}",
            "-t", f"{dur:.2f}",
            "-i", source_path,
            "-vf", f"fps={fps},scale={cw}:{ch}:force_original_aspect_ratio=decrease,pad={cw}:{ch}:(ow-iw)/2:(oh-ih)/2",
            "-c:v", "libx264",
            "-preset", settings.ffmpeg_preset,
            "-crf", "22",
            "-pix_fmt", "yuv420p",
            "-threads", str(settings.ffmpeg_threads),
            "-x264-params", "rc-lookahead=10:ref=1:bframes=0",
            "-c:a", "aac",
            "-b:a", "128k",
            str(part),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=180)
        if proc.returncode != 0:
            raise RuntimeError(f"FFmpeg compilation part failed: {proc.stderr[-400:]}")
        part_files.append(part)

    concat_list.write_text(
        "\n".join(f"file '{p.resolve().as_posix()}'" for p in part_files),
        encoding="utf-8",
    )

    merge_cmd = [
        "ffmpeg", "-y",
        "-f", "concat",
        "-safe", "0",
        "-i", str(concat_list),
        "-c", "copy",
        "-movflags", "+faststart",
        str(out_file),
    ]
    proc = subprocess.run(merge_cmd, capture_output=True, text=True, check=False, timeout=180)
    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg compilation concat failed: {proc.stderr[-400:]}")

    subprocess.run(
        ["ffmpeg", "-y", "-ss", "1.0", "-i", str(out_file), "-frames:v", "1", str(thumb_file)],
        capture_output=True,
        check=False,
        timeout=30,
    )

    total_dur = sum(max(1.0, e - s) for s, e in segments)
    return {
        "file_path": str(out_file),
        "thumbnail_path": str(thumb_file) if thumb_file.exists() else "",
        "duration_sec": round(total_dur, 2),
        "file_size_bytes": out_file.stat().st_size if out_file.exists() else 0,
    }
