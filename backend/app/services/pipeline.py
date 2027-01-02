"""End-to-end autonomous job handlers for stream analysis, rendering, and publishing."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import httpx

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    EngineSetting,
    GeneratedClip,
    Highlight,
    PublishJob,
    StreamSession,
)
from app.queue.manager import JobQueueManager
from app.services.clip_generator.renderer import (
    compute_content_hash,
    render_compilation_16_9,
    render_short_9_16,
)
from app.services.highlight_engine.fusion import detect_highlights
from app.services.integrations.youtube_client import YouTubeClient, generate_youtube_metadata
from app.services.logging_service import log_event
from app.services.storage_manager import StorageManager


def get_runtime_setting(db: Session, key: str, default: str) -> str:
    row = db.get(EngineSetting, key)
    return row.value if row else default


def handle_analyze_stream(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    stream_id = int(payload["stream_id"])
    stream = db.get(StreamSession, stream_id)
    if not stream:
        raise ValueError(f"StreamSession #{stream_id} not found")

    stream.status = "analyzing"
    db.flush()

    result = detect_highlights(
        video_path=stream.source_path,
        game_title=stream.game_title,
    )
    stream.duration_sec = result.duration_sec
    stream.fps = result.fps
    stream.resolution = result.resolution
    stream.status = "analyzed"

    created_ids: list[int] = []
    for h in result.highlights:
        hl = Highlight(
            stream_id=stream.id,
            start_sec=h.start_sec,
            end_sec=h.end_sec,
            peak_sec=h.peak_sec,
            score=h.score,
            visual_score=h.visual_score,
            audio_score=h.audio_score,
            ocr_score=h.ocr_score,
            event_label=h.event_label,
            ocr_text=h.ocr_text,
            status="detected",
        )
        db.add(hl)
        db.flush()
        created_ids.append(hl.id)

        auto_render = get_runtime_setting(db, "auto_render", "true").lower() == "true"
        if auto_render:
            JobQueueManager.enqueue(
                db,
                job_type="render_short",
                payload={"highlight_id": hl.id, "stream_id": stream.id},
                idempotency_key=f"render_short_hl_{hl.id}",
                priority=4,
            )

    if len(created_ids) >= 2 and get_runtime_setting(db, "auto_compilation", "true").lower() == "true":
        JobQueueManager.enqueue(
            db,
            job_type="render_compilation",
            payload={"stream_id": stream.id, "highlight_ids": created_ids[:5]},
            idempotency_key=f"render_comp_stream_{stream.id}",
            priority=6,
        )

    log_event(
        db,
        "INFO",
        "highlight_engine",
        f"Analyzed stream #{stream.id} ({stream.game_title}): {len(created_ids)} highlights detected",
        {"stream_id": stream.id, "highlight_ids": created_ids},
    )
    return {"stream_id": stream.id, "highlights_detected": len(created_ids), "highlight_ids": created_ids}


def handle_render_short(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    hl_id = int(payload["highlight_id"])
    hl = db.get(Highlight, hl_id)
    if not hl:
        raise ValueError(f"Highlight #{hl_id} not found")
    stream = db.get(StreamSession, hl.stream_id)
    if not stream:
        raise ValueError(f"StreamSession #{hl.stream_id} not found")

    content_hash = compute_content_hash(stream.source_path, hl.start_sec, hl.end_sec, "short_9_16")
    existing = db.scalar(select(GeneratedClip).where(GeneratedClip.content_hash == content_hash))
    if existing:
        return {"clip_id": existing.id, "deduplicated": True}

    out_path = str(Path(settings.storage_root) / "clips" / f"hlbk_short_s{stream.id}_h{hl.id}.mp4")
    thumb_path = str(Path(settings.storage_root) / "thumbnails" / f"hlbk_short_s{stream.id}_h{hl.id}.jpg")

    rendered = render_short_9_16(
        source_path=stream.source_path,
        start_sec=hl.start_sec,
        end_sec=hl.end_sec,
        output_path=out_path,
        thumbnail_path=thumb_path,
        event_label=hl.event_label,
        game_title=stream.game_title,
    )

    from app.services.storage_s3 import upload_file_to_s3

    stored_video = upload_file_to_s3(rendered["file_path"], f"clips/{Path(out_path).name}", "video/mp4") or rendered["file_path"]
    stored_thumb = (
        upload_file_to_s3(rendered["thumbnail_path"], f"thumbnails/{Path(thumb_path).name}", "image/jpeg")
        if rendered["thumbnail_path"]
        else ""
    ) or rendered["thumbnail_path"]

    meta = generate_youtube_metadata(
        game_title=stream.game_title,
        event_label=hl.event_label,
        format_type="short_9_16",
        ocr_text=hl.ocr_text,
    )

    pub_mode = get_runtime_setting(db, "publishing_mode", settings.publishing_mode)
    auto_approve = pub_mode == "autonomous"

    clip = GeneratedClip(
        highlight_id=hl.id,
        stream_id=stream.id,
        format_type="short_9_16",
        duration_sec=rendered["duration_sec"],
        file_path=stored_video,
        thumbnail_path=stored_thumb,
        content_hash=content_hash,
        title=meta["title"],
        description=meta["description"],
        hashtags=meta["hashtags"],
        pinned_comment=meta["pinned_comment"],
        has_twitch_cta=True,
        approval_status="approved" if auto_approve else "pending",
        publish_status="queued" if auto_approve else "ready",
        file_size_bytes=rendered["file_size_bytes"],
    )
    db.add(clip)
    hl.status = "rendered"
    db.flush()

    if auto_approve:
        JobQueueManager.enqueue(
            db,
            job_type="publish_youtube",
            payload={"clip_id": clip.id},
            idempotency_key=f"publish_yt_clip_{clip.id}",
            priority=5,
        )
        JobQueueManager.enqueue(
            db,
            job_type="publish_twitch",
            payload={"clip_id": clip.id},
            idempotency_key=f"publish_tw_clip_{clip.id}",
            priority=5,
        )

    log_event(
        db,
        "INFO",
        "clip_generator",
        f"Rendered 9:16 Short #{clip.id} ({clip.duration_sec}s) for stream #{stream.id}",
        {"clip_id": clip.id, "approval_status": clip.approval_status},
    )
    return {"clip_id": clip.id, "file_path": clip.file_path, "approval_status": clip.approval_status}


def handle_render_compilation(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    settings = get_settings()
    stream_id = int(payload["stream_id"])
    hl_ids = [int(x) for x in payload.get("highlight_ids", [])]
    stream = db.get(StreamSession, stream_id)
    if not stream:
        raise ValueError(f"StreamSession #{stream_id} not found")

    hls = db.scalars(select(Highlight).where(Highlight.id.in_(hl_ids)).order_by(Highlight.start_sec.asc())).all()
    if not hls:
        return {"skipped": True, "reason": "No highlights"}

    segments = [(h.start_sec, h.end_sec) for h in hls]
    content_hash = compute_content_hash(stream.source_path, segments[0][0], segments[-1][1], "compilation_16_9")
    existing = db.scalar(select(GeneratedClip).where(GeneratedClip.content_hash == content_hash))
    if existing:
        return {"clip_id": existing.id, "deduplicated": True}

    out_path = str(Path(settings.storage_root) / "compilations" / f"hlbk_comp_s{stream.id}.mp4")
    thumb_path = str(Path(settings.storage_root) / "thumbnails" / f"hlbk_comp_s{stream.id}.jpg")

    rendered = render_compilation_16_9(
        source_path=stream.source_path,
        segments=segments,
        output_path=out_path,
        thumbnail_path=thumb_path,
    )
    meta = generate_youtube_metadata(
        game_title=stream.game_title,
        event_label="Top Moments",
        format_type="compilation_16_9",
    )

    clip = GeneratedClip(
        highlight_id=None,
        stream_id=stream.id,
        format_type="compilation_16_9",
        duration_sec=rendered["duration_sec"],
        file_path=rendered["file_path"],
        thumbnail_path=rendered["thumbnail_path"],
        content_hash=content_hash,
        title=meta["title"],
        description=meta["description"],
        hashtags=meta["hashtags"],
        pinned_comment=meta["pinned_comment"],
        has_twitch_cta=True,
        approval_status="pending",
        publish_status="ready",
        file_size_bytes=rendered["file_size_bytes"],
    )
    db.add(clip)
    db.flush()
    log_event(db, "INFO", "clip_generator", f"Rendered 16:9 Compilation #{clip.id} for stream #{stream.id}")
    return {"clip_id": clip.id, "file_path": clip.file_path}


_RETRYABLE_PUBLISH_STATUSES = {
    "failed",
    "skipped_safe_mode",
    "skipped_offline_vod",
    "auth_required",
    "unconfigured",
    "skipped_no_vod",
}


_PUBLISH_LOCKS: dict[tuple[int, str], threading.Lock] = {}
_PUBLISH_LOCKS_GUARD = threading.Lock()


def _get_publish_lock(clip_id: int, platform: str) -> threading.Lock:
    key = (clip_id, platform)
    with _PUBLISH_LOCKS_GUARD:
        lock = _PUBLISH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PUBLISH_LOCKS[key] = lock
        return lock


def _is_definite_non_creation_error(exc: Exception) -> bool:
    """Return True only when we know nothing was created remotely (pre-send error or clear 4xx)."""
    if isinstance(exc, json.JSONDecodeError):
        return False
    if isinstance(exc, httpx.HTTPStatusError):
        return 400 <= exc.response.status_code < 500
    if isinstance(exc, FileNotFoundError):
        return True
    if isinstance(exc, ValueError):
        msg = str(exc).lower()
        return any(token in msg for token in ("is not configured", "not found"))
    if isinstance(exc, RuntimeError):
        msg = str(exc).lower()
        return any(
            token in msg
            for token in ("lost lease", "not configured", "quota exceeded")
        )
    return False


def _begin_publish_attempt(db: Session, clip: GeneratedClip, platform: str) -> tuple[PublishJob | None, dict[str, Any] | None]:
    """Atomically lock the parent clip row, check PublishJob rows, and commit 'uploading' BEFORE API call."""
    # Lock the parent GeneratedClip row on PostgreSQL so first-time concurrent attempts serialize
    clip_stmt = select(GeneratedClip).where(GeneratedClip.id == clip.id)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        clip_stmt = clip_stmt.with_for_update()
    db.scalar(clip_stmt)

    stmt = select(PublishJob).where(
        PublishJob.clip_id == clip.id,
        PublishJob.platform == platform,
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        stmt = stmt.with_for_update()

    rows = db.scalars(stmt).all()
    for r in rows:
        if r.status == "published":
            return None, {"deduplicated": True, "publish_job_id": r.id, "external_url": r.external_url}
        if r.status == "uploading":
            r.status = "manual_review"
            r.error_message = "Unresolved upload (worker interrupted or concurrent attempt); verify on platform before retrying"
            clip.publish_status = "manual_review"
            db.commit()
            log_event(
                db,
                "WARNING",
                f"{platform}_publisher",
                f"Clip #{clip.id} {platform} publish marked manual_review due to unresolved 'uploading' state",
            )
            db.commit()
            return None, {"manual_review": True, "publish_job_id": r.id, "status": "manual_review"}
        if r.status == "manual_review":
            return None, {"manual_review": True, "publish_job_id": r.id, "status": "manual_review"}
        if r.status == "dismissed":
            return None, {"dismissed": True, "publish_job_id": r.id, "status": "dismissed"}

    # Reuse a retryable row (failed / skipped_safe_mode) or create a new PublishJob
    pub_job = next((r for r in rows if r.status in _RETRYABLE_PUBLISH_STATUSES), None)
    if pub_job is None:
        pub_job = PublishJob(clip_id=clip.id, platform=platform, status="uploading")
        db.add(pub_job)
    else:
        pub_job.status = "uploading"
        pub_job.error_message = None

    clip.publish_status = "uploading"
    db.commit()  # Committed BEFORE calling external API so crashes leave 'uploading' visible
    return pub_job, None


def handle_publish_youtube(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    clip_id = int(payload["clip_id"])
    with _get_publish_lock(clip_id, "youtube"):
        return _handle_publish_youtube_locked(db, payload)


def _handle_publish_youtube_locked(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    clip_id = int(payload["clip_id"])
    clip = db.get(GeneratedClip, clip_id)
    if not clip:
        raise ValueError(f"GeneratedClip #{clip_id} not found")

    if clip.approval_status != "approved":
        return {"skipped": True, "reason": f"Clip approval_status is {clip.approval_status}"}

    job_id = payload.get("_job_id")
    worker_id = payload.get("_worker_id")
    if job_id is not None and worker_id is not None:
        if not JobQueueManager.owns_lease(db, int(job_id), str(worker_id)):
            raise RuntimeError(f"Worker {worker_id} lost lease before YouTube publish for clip #{clip_id}")

    pub_job, early_result = _begin_publish_attempt(db, clip, "youtube")
    if early_result is not None:
        return early_result
    assert pub_job is not None

    yt = YouTubeClient()
    tags = [t.lstrip("#") for t in clip.hashtags.split() if t.strip()]

    try:
        res = asyncio.run(
            yt.upload_video(
                db=db,
                file_path=clip.file_path,
                title=clip.title,
                description=clip.description,
                tags=tags,
                pinned_comment=clip.pinned_comment,
            )
        )
    except Exception as exc:
        if _is_definite_non_creation_error(exc):
            pub_job.status = "failed"
            pub_job.error_message = str(exc)[:500]
            clip.publish_status = "failed"
            db.commit()
            raise
        pub_job.status = "manual_review"
        pub_job.error_message = f"Uncertain YouTube outcome ({type(exc).__name__}): verify on YouTube before retrying"
        clip.publish_status = "manual_review"
        db.commit()
        log_event(db, "WARNING", "youtube_publisher", f"Clip #{clip.id} marked manual_review: {type(exc).__name__}")
        db.commit()
        return {"manual_review": True, "publish_job_id": pub_job.id, "status": "manual_review"}

    pub_job.status = res["status"]
    pub_job.external_video_id = res.get("external_video_id")
    pub_job.external_url = res.get("external_url")
    pub_job.pinned_comment_posted = bool(res.get("pinned_comment_posted", False))
    pub_job.quota_cost = int(res.get("quota_cost", 0))
    if res.get("simulated"):
        pub_job.error_message = res.get("reason")
    clip.publish_status = "published" if res["status"] == "published" else res["status"]
    db.commit()  # Committed immediately after API returns, independent of job completion

    log_event(
        db,
        "INFO",
        "youtube_publisher",
        f"YouTube publish for clip #{clip.id}: {pub_job.status}",
        {"clip_id": clip.id, "simulated": res.get("simulated"), "url": pub_job.external_url},
    )
    db.commit()
    return {"publish_job_id": pub_job.id, **res}


def handle_publish_twitch(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Create a real Twitch Clip from the corresponding Twitch VOD via POST /helix/videos/clips."""
    clip_id = int(payload["clip_id"])
    with _get_publish_lock(clip_id, "twitch"):
        return _handle_publish_twitch_locked(db, payload)


def _handle_publish_twitch_locked(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    from app.services.integrations.twitch_client import TwitchClient

    settings = get_settings()
    clip_id = int(payload["clip_id"])
    clip = db.get(GeneratedClip, clip_id)
    if not clip:
        raise ValueError(f"GeneratedClip #{clip_id} not found")
    if clip.approval_status != "approved":
        return {"skipped": True, "reason": f"Clip approval_status is {clip.approval_status}"}

    job_id = payload.get("_job_id")
    worker_id = payload.get("_worker_id")
    if job_id is not None and worker_id is not None:
        if not JobQueueManager.owns_lease(db, int(job_id), str(worker_id)):
            raise RuntimeError(f"Worker {worker_id} lost lease before Twitch clip publish for clip #{clip_id}")

    pub_job, early_result = _begin_publish_attempt(db, clip, "twitch")
    if early_result is not None:
        return early_result
    assert pub_job is not None

    if settings.dev_safe_mode:
        pub_job.status = "skipped_safe_mode"
        pub_job.error_message = "DEV_SAFE_MODE=true"
        db.commit()
        return {"publish_job_id": pub_job.id, "status": pub_job.status, "simulated": True}

    stream = db.get(StreamSession, clip.stream_id)
    ext_id = (stream.external_id or "") if stream else ""
    if not ext_id.startswith("twitch_vod_"):
        pub_job.status = "skipped_no_vod"
        pub_job.error_message = "Clip source is not a Twitch VOD"
        db.commit()
        return {"publish_job_id": pub_job.id, "status": pub_job.status}

    vod_id = ext_id.replace("twitch_vod_", "", 1)
    hl = db.get(Highlight, clip.highlight_id) if clip.highlight_id else None
    if hl is not None:
        dur = max(5.0, min(60.0, round(hl.end_sec - hl.start_sec, 1)))
        vod_offset = max(int(round(dur)), int(round(hl.end_sec)))
    else:
        dur = max(5.0, min(60.0, round(clip.duration_sec, 1)))
        vod_offset = int(round(dur))

    twitch = TwitchClient()
    try:
        res = asyncio.run(
            twitch.create_clip_from_vod(
                vod_id=vod_id,
                vod_offset=vod_offset,
                duration=dur,
                title=clip.title,
                db=db,
            )
        )
    except Exception as exc:
        if _is_definite_non_creation_error(exc):
            pub_job.status = "failed"
            pub_job.error_message = str(exc)[:500]
            db.commit()
            raise
        pub_job.status = "manual_review"
        pub_job.error_message = f"Uncertain Twitch outcome ({type(exc).__name__}): verify on Twitch before retrying"
        clip.publish_status = "manual_review"
        db.commit()
        log_event(db, "WARNING", "twitch_publisher", f"Clip #{clip.id} marked manual_review: {type(exc).__name__}")
        db.commit()
        return {"manual_review": True, "publish_job_id": pub_job.id, "status": "manual_review"}

    pub_job.status = res.get("status", "failed")
    pub_job.external_video_id = res.get("clip_id")
    pub_job.external_url = res.get("url")
    if not res.get("created"):
        pub_job.error_message = res.get("reason")
    if pub_job.status == "manual_review":
        clip.publish_status = "manual_review"
    db.commit()  # Committed immediately after API returns, independent of job completion

    log_event(
        db,
        "INFO",
        "twitch_publisher",
        f"Twitch VOD clip publish for clip #{clip.id} (vod {vod_id}): {pub_job.status}",
        {"clip_id": clip.id, "vod_id": vod_id, "url": pub_job.external_url},
    )
    db.commit()
    return {"publish_job_id": pub_job.id, **res}


def handle_cleanup_storage(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    return StorageManager.cleanup_temp_files(db=db, max_age_hours=payload.get("max_age_hours"))


def handle_sync_twitch_vods(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """Autonomous cloud worker job: poll Twitch VODs for hlbk_24k, download new ones, and queue analysis."""
    from app.services.integrations.twitch_client import TwitchClient

    settings = get_settings()
    twitch = TwitchClient()
    if not twitch.is_configured:
        return {"skipped": True, "reason": "Twitch API credentials not configured"}

    limit = int(payload.get("limit", 3))
    vods = asyncio.run(twitch.get_recent_vods(limit=limit))
    ingested: list[int] = []

    for vod in vods:
        vod_id = str(vod["id"])
        existing = db.scalar(select(StreamSession).where(StreamSession.external_id == f"twitch_vod_{vod_id}"))
        if existing:
            continue

        out_path = str(Path(settings.storage_root) / "streams" / f"twitch_vod_{vod_id}.mp4")
        twitch.download_vod(vod["url"], out_path)

        stream = StreamSession(
            external_id=f"twitch_vod_{vod_id}",
            title=vod.get("title") or f"Twitch VOD {vod_id}",
            game_title=vod.get("game_name") or "Twitch Stream",
            source_type="twitch_vod",
            source_path=out_path,
            status="ingested",
        )
        db.add(stream)
        db.flush()
        JobQueueManager.enqueue(
            db,
            job_type="analyze_stream",
            payload={"stream_id": stream.id},
            idempotency_key=f"analyze_stream_{stream.id}",
            priority=3,
        )
        ingested.append(stream.id)

    log_event(db, "INFO", "twitch_sync", f"Synced {len(ingested)} new Twitch VODs for {settings.twitch_channel}")

    # If triggered by stream.offline and Twitch hasn't finalized the archive VOD yet, schedule one retry
    if not ingested and payload.get("source") == "eventsub_offline" and not payload.get("retry_done"):
        JobQueueManager.enqueue(
            db,
            job_type="sync_twitch_vods",
            payload={"limit": limit, "source": "eventsub_offline", "retry_done": True},
            idempotency_key=f"eventsub_vod_retry_{payload.get('msg_id', 'latest')}",
            priority=3,
            delay_seconds=120,
        )

    return {"synced_stream_ids": ingested}


DEFAULT_LIVE_TITLE_TEMPLATE = "{game} Live Gameplay | hlbk_24k"
DEFAULT_LIVE_DESC_TEMPLATE = (
    "Playing {game} live!\n"
    "Watch live on Twitch: https://twitch.tv/hlbk_24k\n\n"
    "#gaming #livestream"
)


def handle_auto_title_live(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    """On Twitch stream.online: fetch game from Helix, update active YouTube broadcast & Twitch title."""
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_live import YouTubeLiveManager

    if get_runtime_setting(db, "auto_title_enabled", "true").lower() != "true":
        return {"skipped": True, "reason": "auto_title_enabled is false"}

    twitch = TwitchClient()
    status = asyncio.run(twitch.get_channel_status())
    game_name = str(status.get("game_name") or "").strip()
    if not status.get("is_live") or not game_name or game_name in ("Offline", "Unavailable", "Any Game (Universal Mode)"):
        raise RuntimeError("Twitch stream not live or game_name unavailable in Helix yet; will retry")

    title_tpl = get_runtime_setting(db, "live_title_template", DEFAULT_LIVE_TITLE_TEMPLATE)
    desc_tpl = get_runtime_setting(db, "live_description_template", DEFAULT_LIVE_DESC_TEMPLATE)
    title = title_tpl.replace("{game}", game_name)[:100]
    description = desc_tpl.replace("{game}", game_name)[:5000]

    yt_live = YouTubeLiveManager()
    yt_res = asyncio.run(yt_live.update_active_broadcast_metadata(db, title=title, description=description))
    try:
        tw_res = asyncio.run(twitch.update_channel_title(title=title, db=db))
    except Exception as exc:
        tw_res = {
            "updated": False,
            "status": "error",
            "error": f"{type(exc).__name__}: {str(exc)[:200]}",
        }
        log_event(db, "WARNING", "live_auto_title", f"Twitch title update failed (YouTube preserved): {type(exc).__name__}")

    log_event(
        db,
        "INFO",
        "live_auto_title",
        f"Auto-titled live broadcast for '{game_name}': YT={yt_res.get('broadcast_ids')}, Twitch={tw_res.get('status')}",
        {"game_name": game_name, "youtube": yt_res, "twitch": tw_res},
    )
    db.commit()
    return {"game_name": game_name, "title": title, "youtube": yt_res, "twitch": tw_res}


JOB_HANDLERS = {
    "analyze_stream": handle_analyze_stream,
    "render_short": handle_render_short,
    "render_compilation": handle_render_compilation,
    "publish_youtube": handle_publish_youtube,
    "publish_twitch": handle_publish_twitch,
    "cleanup_storage": handle_cleanup_storage,
    "sync_twitch_vods": handle_sync_twitch_vods,
    "auto_title_live": handle_auto_title_live,
}


def execute_job(
    db: Session,
    job_type: str,
    payload_json: str,
    job_id: int | None = None,
    worker_id: str | None = None,
) -> dict[str, Any]:
    handler = JOB_HANDLERS.get(job_type)
    if not handler:
        raise ValueError(f"Unknown job_type: {job_type}")
    payload = json.loads(payload_json or "{}")
    if job_id is not None:
        payload["_job_id"] = job_id
    if worker_id is not None:
        payload["_worker_id"] = worker_id
    return handler(db, payload)
