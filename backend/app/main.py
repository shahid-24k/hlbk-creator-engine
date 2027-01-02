"""FastAPI control plane for HLBK Creator Engine."""
from __future__ import annotations

import os
import shutil
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

# Ensure backend/ is on sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.config import get_settings, mask_secret
from app.database import get_db, init_db
from app.models import (
    BackgroundJob,
    EngineSetting,
    GeneratedClip,
    Highlight,
    PublishJob,
    StreamSession,
    SystemLog,
    WorkerHeartbeat,
)
from app.queue.manager import JobQueueManager
from app.services.integrations.twitch_client import TwitchClient
from app.services.integrations.youtube_client import YouTubeClient
from app.services.integrations.youtube_live import YouTubeLiveManager
from app.services.logging_service import log_event
from app.services.pipeline import (
    DEFAULT_LIVE_DESC_TEMPLATE,
    DEFAULT_LIVE_TITLE_TEMPLATE,
    get_runtime_setting,
)
from app.services.storage_manager import StorageManager
from app.services.streaming.bridge_hub import dispatch_obs_command, get_effective_obs_health, obs_bridge_hub
from app.services.streaming.multistream import MultistreamManager
from app.services.streaming.obs_controller import OBSController
from app.worker import run_once


@asynccontextmanager
async def lifespan(_app: FastAPI):
    import subprocess

    settings = get_settings()
    settings.ensure_directories()
    init_db()

    worker_proc = None
    if settings.embedded_worker:
        # Run worker in a separate OS process so OpenCV/FFmpeg CPU work never holds uvicorn's GIL
        # or blocks Render's 5-second HTTP /api/health checks.
        worker_proc = subprocess.Popen([sys.executable, "-m", "app.worker"])

    try:
        yield
    finally:
        if worker_proc is not None and worker_proc.poll() is None:
            worker_proc.terminate()
            try:
                worker_proc.wait(timeout=3.0)
            except subprocess.TimeoutExpired:
                worker_proc.kill()


app = FastAPI(
    title="HLBK Creator Engine API",
    description="Stream. Detect. Create. Publish. | Twitch: hlbk_24k",
    version="1.0.0",
    lifespan=lifespan,
)

settings = get_settings()
settings.ensure_directories()

_cors_list = [o.strip() for o in settings.cors_origins.split(",") if o.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_list,
    allow_credentials=_cors_list != ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.mount("/media", StaticFiles(directory=settings.storage_root), name="media")


class StreamIngestRequest(BaseModel):
    title: str
    game_title: str = "Unknown Game"
    source_path: str
    source_type: str = "local"
    auto_analyze: bool = True


class SettingsUpdateRequest(BaseModel):
    publishing_mode: str | None = None
    auto_render: bool | None = None
    auto_compilation: bool | None = None
    auto_title_enabled: bool | None = None
    live_title_template: str | None = None
    live_description_template: str | None = None


def require_api_auth(request: Request) -> None:
    """Require Bearer API_AUTH_TOKEN on protected routes; fail closed in production if unset."""
    import hmac

    s = get_settings()
    expected = (s.api_auth_token or "").strip()
    if not expected:
        if s.app_env == "production":
            raise HTTPException(
                status_code=503,
                detail="API_AUTH_TOKEN is not configured in production",
            )
        return

    auth_header = request.headers.get("authorization", "")
    provided = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    if not provided and request.url.path == "/api/streams/rtmp-webhook":
        provided = request.query_params.get("token", "").strip()
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="Unauthorized: invalid or missing API_AUTH_TOKEN")


@app.get("/api/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, Any]:
    workers = db.scalars(select(WorkerHeartbeat).order_by(desc(WorkerHeartbeat.last_seen_at))).all()
    storage = StorageManager.get_usage_summary()
    return {
        "status": "ok",
        "brand": "HLBK Creator Engine",
        "twitch_channel": settings.twitch_channel,
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        "tesseract_available": bool(shutil.which("tesseract")),
        "storage": storage,
        "workers": [
            {
                "worker_id": w.worker_id,
                "hostname": w.hostname,
                "status": w.status,
                "active_jobs": w.active_jobs,
                "last_seen_at": w.last_seen_at.isoformat(),
            }
            for w in workers
        ],
    }


@app.get("/api/overview", dependencies=[Depends(require_api_auth)])
async def get_overview(db: Session = Depends(get_db)) -> dict[str, Any]:
    twitch = TwitchClient()
    yt = YouTubeClient()
    obs = OBSController()

    twitch_status = await twitch.get_channel_status()
    obs_health = await get_effective_obs_health()
    yt_quota = yt.get_quota_status(db)

    streams_count = db.scalar(select(func.count(StreamSession.id))) or 0
    highlights_count = db.scalar(select(func.count(Highlight.id))) or 0
    clips_count = db.scalar(select(func.count(GeneratedClip.id))) or 0
    published_count = db.scalar(select(func.count(PublishJob.id)).where(PublishJob.status == "published")) or 0
    queued_jobs = db.scalar(select(func.count(BackgroundJob.id)).where(BackgroundJob.status.in_(["queued", "running"]))) or 0
    failed_jobs = db.scalar(select(func.count(BackgroundJob.id)).where(BackgroundJob.status == "dead_letter")) or 0

    cfg_summary = settings.safe_summary()
    yt_ready = yt.has_refresh_token(db)
    cfg_summary["youtube_configured"] = yt_ready

    return {
        "config": cfg_summary,
        "runtime": {
            "publishing_mode": get_runtime_setting(db, "publishing_mode", settings.publishing_mode),
            "auto_render": get_runtime_setting(db, "auto_render", "true") == "true",
            "auto_compilation": get_runtime_setting(db, "auto_compilation", "true") == "true",
            "auto_title_enabled": get_runtime_setting(db, "auto_title_enabled", "true") == "true",
            "live_title_template": get_runtime_setting(db, "live_title_template", DEFAULT_LIVE_TITLE_TEMPLATE),
            "live_description_template": get_runtime_setting(db, "live_description_template", DEFAULT_LIVE_DESC_TEMPLATE),
        },
        "kpis": {
            "streams": streams_count,
            "highlights": highlights_count,
            "clips": clips_count,
            "published_shorts": published_count,
            "queued_jobs": queued_jobs,
            "failed_jobs": failed_jobs,
        },
        "twitch": twitch_status,
        "youtube": {
            "configured": yt_ready,
            "quota": yt_quota,
        },
        "obs": obs_health,
        "storage": StorageManager.get_usage_summary(),
    }


@app.get("/api/streams", dependencies=[Depends(require_api_auth)])
def list_streams(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(select(StreamSession).order_by(desc(StreamSession.created_at)).limit(50)).all()
    return [
        {
            "id": s.id,
            "title": s.title,
            "game_title": s.game_title,
            "source_type": s.source_type,
            "source_path": s.source_path,
            "duration_sec": s.duration_sec,
            "fps": s.fps,
            "resolution": s.resolution,
            "status": s.status,
            "created_at": s.created_at.isoformat(),
        }
        for s in rows
    ]


def _validate_safe_media_path(raw_path: str) -> Path:
    """Prevent path traversal and arbitrary filesystem reads."""
    candidate = Path(raw_path).resolve()
    allowed_roots = [
        Path(settings.storage_root).resolve(),
        Path(settings.temp_dir).resolve(),
        Path("./data").resolve(),
        Path("./data_test").resolve(),
    ]
    for extra in settings.allowed_ingest_dirs.split(","):
        if extra.strip():
            allowed_roots.append(Path(extra.strip()).resolve())

    if not any(candidate == root or root in candidate.parents for root in allowed_roots):
        raise HTTPException(
            status_code=403,
            detail="Access denied: source_path must be inside configured storage or allowed ingest directories",
        )
    if not candidate.exists() or not candidate.is_file():
        raise HTTPException(status_code=400, detail="Source video not found")
    return candidate


@app.post("/api/streams/ingest", dependencies=[Depends(require_api_auth)])
def ingest_stream(req: StreamIngestRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    safe_path = _validate_safe_media_path(req.source_path)

    stream = StreamSession(
        title=req.title[:256],
        game_title=req.game_title[:128],
        source_type=req.source_type,
        source_path=str(safe_path),
        status="ingested",
    )
    db.add(stream)
    db.flush()

    job_id = None
    if req.auto_analyze:
        job = JobQueueManager.enqueue(
            db,
            job_type="analyze_stream",
            payload={"stream_id": stream.id},
            idempotency_key=f"analyze_stream_{stream.id}",
            priority=3,
        )
        job_id = job.id

    log_event(db, "INFO", "ingest", f"Ingested stream #{stream.id}: {stream.title} ({stream.game_title})")
    db.commit()
    return {"stream_id": stream.id, "job_id": job_id, "status": stream.status}


_ALLOWED_VIDEO_EXTS = {".mp4", ".mkv", ".flv", ".mov", ".avi", ".webm"}


@app.post("/api/streams/upload", dependencies=[Depends(require_api_auth)])
async def upload_stream_file(
    file: UploadFile = File(...),
    title: str = Form("Uploaded Gameplay"),
    game_title: str = Form("Unknown Game"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_name = Path(file.filename or "upload.mp4").name  # Strip any directory traversal
    ext = Path(raw_name).suffix.lower() or ".mp4"
    if ext not in _ALLOWED_VIDEO_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported video format: {ext}")
    dest = Path(settings.storage_root) / "streams" / raw_name
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("wb") as f:
        while chunk := await file.read(1024 * 1024):
            f.write(chunk)

    stream = StreamSession(
        title=title,
        game_title=game_title,
        source_type="local",
        source_path=str(dest),
        status="ingested",
    )
    db.add(stream)
    db.flush()
    job = JobQueueManager.enqueue(
        db,
        job_type="analyze_stream",
        payload={"stream_id": stream.id},
        idempotency_key=f"analyze_stream_{stream.id}",
        priority=3,
    )
    db.commit()
    return {"stream_id": stream.id, "job_id": job.id, "file_path": str(dest)}


@app.post("/api/streams/{stream_id}/analyze", dependencies=[Depends(require_api_auth)])
def trigger_analyze(stream_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    stream = db.get(StreamSession, stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    job = JobQueueManager.enqueue(
        db,
        job_type="analyze_stream",
        payload={"stream_id": stream.id},
        idempotency_key=f"analyze_stream_{stream.id}_manual",
        priority=2,
    )
    db.commit()
    return {"job_id": job.id, "status": job.status}


@app.post("/api/streams/rtmp-webhook", dependencies=[Depends(require_api_auth)])
def rtmp_record_done_webhook(
    path: str = Form(...),
    name: str = Form("hlbk_stream"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Webhook called by nginx-rtmp on_record_done to auto-ingest finished live streams."""
    safe_path = _validate_safe_media_path(path)
    stream = StreamSession(
        title=f"Live Stream ({name[:64]})",
        game_title="Live Gameplay",
        source_type="rtmp_live",
        source_path=str(safe_path),
        status="ingested",
    )
    db.add(stream)
    db.flush()
    job = JobQueueManager.enqueue(
        db,
        job_type="analyze_stream",
        payload={"stream_id": stream.id},
        idempotency_key=f"analyze_stream_{stream.id}",
        priority=2,
    )
    log_event(db, "INFO", "rtmp_webhook", f"Auto-ingested RTMP recording #{stream.id}: {path}")
    db.commit()
    return {"stream_id": stream.id, "job_id": job.id}


@app.post("/api/twitch/sync-vods", dependencies=[Depends(require_api_auth)])
def trigger_twitch_vod_sync(limit: int = 3, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Queue a cloud worker job to poll & download recent Twitch VODs for hlbk_24k."""
    job = JobQueueManager.enqueue(
        db,
        job_type="sync_twitch_vods",
        payload={"limit": limit},
        idempotency_key=f"sync_twitch_vods_{limit}",
        priority=3,
        allow_requeue_completed=True,
    )
    db.commit()
    return {"job_id": job.id, "status": job.status}


@app.post("/api/webhooks/twitch-eventsub")
async def twitch_eventsub_webhook(request: Request, db: Session = Depends(get_db)):
    """Verify Twitch EventSub HMAC signature and trigger instant VOD sync on stream.offline."""
    import hashlib
    import hmac
    import json

    secret = get_settings().twitch_eventsub_secret
    if not secret:
        raise HTTPException(status_code=503, detail="TWITCH_EVENTSUB_SECRET is not configured")

    msg_id = request.headers.get("Twitch-Eventsub-Message-Id", "")
    msg_ts = request.headers.get("Twitch-Eventsub-Message-Timestamp", "")
    msg_sig = request.headers.get("Twitch-Eventsub-Message-Signature", "")
    msg_type = request.headers.get("Twitch-Eventsub-Message-Type", "")
    raw_body = await request.body()

    hmac_payload = msg_id.encode("utf-8") + msg_ts.encode("utf-8") + raw_body
    expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), hmac_payload, hashlib.sha256).hexdigest()
    if not msg_sig or not hmac.compare_digest(msg_sig, expected_sig):
        raise HTTPException(status_code=403, detail="Invalid Twitch EventSub signature")

    payload = json.loads(raw_body.decode("utf-8") or "{}")

    if msg_type == "webhook_callback_verification":
        challenge = payload.get("challenge", "")
        return Response(content=challenge, media_type="text/plain", status_code=200)

    if msg_type == "revocation":
        sub_type = payload.get("subscription", {}).get("type", "unknown")
        log_event(db, "WARNING", "twitch_eventsub", f"EventSub subscription revoked: {sub_type}")
        db.commit()
        return {"received": True, "revoked": True}

    if msg_type == "notification":
        sub_type = payload.get("subscription", {}).get("type", "")
        if sub_type == "stream.online":
            if get_runtime_setting(db, "auto_title_enabled", "true").lower() != "true":
                log_event(db, "INFO", "twitch_eventsub", "Stream online received; auto-titling is disabled")
                db.commit()
                return {"received": True, "auto_title_skipped": True}
            event = payload.get("event") or {}
            job = JobQueueManager.enqueue(
                db,
                job_type="auto_title_live",
                payload={
                    "source": "eventsub_online",
                    "msg_id": msg_id or "latest",
                    "broadcaster_user_id": str(event.get("broadcaster_user_id") or ""),
                },
                idempotency_key=f"eventsub_online_{msg_id or 'latest'}",
                priority=1,
                max_attempts=8,
                delay_seconds=5,
            )
            log_event(db, "INFO", "twitch_eventsub", f"Stream online received; queued auto-title job #{job.id}")
            db.commit()
            return {"received": True, "job_id": job.id}
        if sub_type == "stream.offline":
            # Delay 90s so Twitch finishes publishing the archive VOD before we query /helix/videos
            job = JobQueueManager.enqueue(
                db,
                job_type="sync_twitch_vods",
                payload={"limit": 3, "source": "eventsub_offline", "msg_id": msg_id or "latest"},
                idempotency_key=f"eventsub_vod_{msg_id or 'latest'}",
                priority=2,
                delay_seconds=90,
            )
            log_event(db, "INFO", "twitch_eventsub", f"Stream offline received; scheduled VOD sync job #{job.id} (+90s)")
            db.commit()
            return {"received": True, "job_id": job.id}

    return {"received": True}


@app.get("/api/webhooks/twitch-eventsub/status", dependencies=[Depends(require_api_auth)])
async def twitch_eventsub_status() -> dict[str, Any]:
    """Return non-sensitive Twitch EventSub subscription status."""
    twitch = TwitchClient()
    secret_set = bool(get_settings().twitch_eventsub_secret)
    subs = await twitch.list_eventsub_subscriptions()
    offline_subs = [
        {"id": s.get("id"), "status": s.get("status"), "type": s.get("type"), "callback": s.get("transport", {}).get("callback")}
        for s in subs
        if s.get("type") in ("stream.offline", "stream.online")
    ]
    return {"secret_configured": secret_set, "subscriptions": offline_subs}


@app.post("/api/webhooks/twitch-eventsub/register", dependencies=[Depends(require_api_auth)])
async def register_twitch_eventsub(
    broadcaster_user_id: str = "1623413145",
    callback_url: str = "https://hlbk-creator-engine-api.onrender.com/api/webhooks/twitch-eventsub",
) -> dict[str, Any]:
    """Register Twitch stream.offline EventSub webhook using Render's configured secret."""
    secret = get_settings().twitch_eventsub_secret
    if not secret:
        raise HTTPException(status_code=503, detail="TWITCH_EVENTSUB_SECRET is not configured")
    twitch = TwitchClient()
    try:
        res = await twitch.register_stream_offline_eventsub(
            broadcaster_user_id=broadcaster_user_id,
            callback_url=callback_url,
            secret=secret,
        )
        online_res = await twitch.register_eventsub_subscription(
            event_type="stream.online",
            broadcaster_user_id=broadcaster_user_id,
            callback_url=callback_url,
            secret=secret,
        )
        sub = res.get("subscription") or {}
        online_sub = online_res.get("subscription") or {}
        return {
            "already_registered": res.get("already_registered", False),
            "id": sub.get("id"),
            "status": sub.get("status"),
            "type": sub.get("type"),
            "callback": sub.get("transport", {}).get("callback"),
            "online_subscription": {
                "already_registered": online_res.get("already_registered", False),
                "id": online_sub.get("id"),
                "status": online_sub.get("status"),
                "type": online_sub.get("type"),
            },
        }
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Twitch EventSub registration failed: {type(exc).__name__}")


@app.get("/api/highlights", dependencies=[Depends(require_api_auth)])
def list_highlights(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(select(Highlight).order_by(desc(Highlight.score)).limit(100)).all()
    return [
        {
            "id": h.id,
            "stream_id": h.stream_id,
            "start_sec": h.start_sec,
            "end_sec": h.end_sec,
            "peak_sec": h.peak_sec,
            "score": h.score,
            "visual_score": h.visual_score,
            "audio_score": h.audio_score,
            "ocr_score": h.ocr_score,
            "event_label": h.event_label,
            "ocr_text": h.ocr_text,
            "status": h.status,
            "created_at": h.created_at.isoformat(),
        }
        for h in rows
    ]


@app.get("/api/clips", dependencies=[Depends(require_api_auth)])
def list_clips(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(select(GeneratedClip).order_by(desc(GeneratedClip.created_at)).limit(100)).all()
    storage_root = Path(settings.storage_root).resolve()

    def _to_media_url(path_str: str) -> str:
        if not path_str:
            return ""
        if path_str.startswith("http://") or path_str.startswith("https://"):
            return path_str
        try:
            rel = Path(path_str).resolve().relative_to(storage_root)
            return f"/media/{rel.as_posix()}"
        except Exception:
            return ""

    clip_ids = [c.id for c in rows]
    pub_rows = db.scalars(select(PublishJob).where(PublishJob.clip_id.in_(clip_ids))).all() if clip_ids else []
    pubs_by_clip: dict[int, dict[str, Any]] = {}
    for p in pub_rows:
        pubs_by_clip.setdefault(p.clip_id, {})[p.platform] = {
            "status": p.status,
            "url": p.external_url,
            "error": p.error_message,
        }

    return [
        {
            "id": c.id,
            "highlight_id": c.highlight_id,
            "stream_id": c.stream_id,
            "format_type": c.format_type,
            "duration_sec": c.duration_sec,
            "media_url": _to_media_url(c.file_path),
            "thumbnail_url": _to_media_url(c.thumbnail_path),
            "title": c.title,
            "description": c.description,
            "hashtags": c.hashtags,
            "pinned_comment": c.pinned_comment,
            "has_twitch_cta": c.has_twitch_cta,
            "approval_status": c.approval_status,
            "publish_status": c.publish_status,
            "platforms": pubs_by_clip.get(c.id, {}),
            "file_size_mb": round(c.file_size_bytes / (1024 ** 2), 2),
            "created_at": c.created_at.isoformat(),
        }
        for c in rows
    ]


@app.post("/api/clips/{clip_id}/approve", dependencies=[Depends(require_api_auth)])
def approve_clip(clip_id: int, auto_publish: bool = True, db: Session = Depends(get_db)) -> dict[str, Any]:
    clip = db.get(GeneratedClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    clip.approval_status = "approved"
    job_id = None
    twitch_job_id = None
    if auto_publish:
        yt_blocked = db.scalar(
            select(PublishJob).where(
                PublishJob.clip_id == clip.id,
                PublishJob.platform == "youtube",
                PublishJob.status.in_(["published", "uploading", "manual_review", "dismissed"]),
            )
        )
        tw_blocked = db.scalar(
            select(PublishJob).where(
                PublishJob.clip_id == clip.id,
                PublishJob.platform == "twitch",
                PublishJob.status.in_(["published", "uploading", "manual_review", "dismissed"]),
            )
        )
        if not yt_blocked or not tw_blocked:
            clip.publish_status = "queued"
        if not yt_blocked:
            job = JobQueueManager.enqueue(
                db,
                job_type="publish_youtube",
                payload={"clip_id": clip.id},
                idempotency_key=f"publish_yt_clip_{clip.id}",
                priority=4,
                allow_requeue_completed=True,
            )
            job_id = job.id
        if not tw_blocked:
            tw_job = JobQueueManager.enqueue(
                db,
                job_type="publish_twitch",
                payload={"clip_id": clip.id},
                idempotency_key=f"publish_tw_clip_{clip.id}",
                priority=5,
                allow_requeue_completed=True,
            )
            twitch_job_id = tw_job.id
    db.commit()
    return {
        "clip_id": clip.id,
        "approval_status": clip.approval_status,
        "publish_job_id": job_id,
        "twitch_publish_job_id": twitch_job_id,
    }


@app.post("/api/clips/{clip_id}/reject", dependencies=[Depends(require_api_auth)])
def reject_clip(clip_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    clip = db.get(GeneratedClip, clip_id)
    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")
    clip.approval_status = "rejected"
    db.commit()
    return {"clip_id": clip.id, "approval_status": "rejected"}


@app.get("/api/publish-jobs", dependencies=[Depends(require_api_auth)])
def list_publish_jobs(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(select(PublishJob).order_by(desc(PublishJob.created_at)).limit(100)).all()
    return [
        {
            "id": p.id,
            "clip_id": p.clip_id,
            "platform": p.platform,
            "status": p.status,
            "external_video_id": p.external_video_id,
            "external_url": p.external_url,
            "pinned_comment_posted": p.pinned_comment_posted,
            "quota_cost": p.quota_cost,
            "error_message": p.error_message,
            "created_at": p.created_at.isoformat(),
        }
        for p in rows
    ]


_RESOLVE_LOCKS: dict[int, threading.Lock] = {}
_RESOLVE_LOCKS_GUARD = threading.Lock()


def _get_resolve_lock(publish_job_id: int) -> threading.Lock:
    with _RESOLVE_LOCKS_GUARD:
        lock = _RESOLVE_LOCKS.get(publish_job_id)
        if lock is None:
            lock = threading.Lock()
            _RESOLVE_LOCKS[publish_job_id] = lock
        return lock


class ResolvePublishJobRequest(BaseModel):
    resolution: Literal["mark_published", "retry_publish", "dismiss"]
    external_url: str | None = None
    external_video_id: str | None = None


@app.post("/api/publish-jobs/{publish_job_id}/resolve", dependencies=[Depends(require_api_auth)])
def resolve_publish_job(
    publish_job_id: int,
    req: ResolvePublishJobRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    with _get_resolve_lock(publish_job_id):
        stmt = select(PublishJob).where(PublishJob.id == publish_job_id)
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        pub_job = db.scalar(stmt)
        if not pub_job:
            raise HTTPException(status_code=404, detail="PublishJob not found")
        if pub_job.status != "manual_review":
            raise HTTPException(
                status_code=409,
                detail=f"PublishJob #{publish_job_id} is '{pub_job.status}', expected 'manual_review'",
            )

        clip = db.get(GeneratedClip, pub_job.clip_id)
        if not clip:
            raise HTTPException(status_code=404, detail="Parent GeneratedClip not found")

        enqueued_job_id: int | None = None
        if req.resolution == "mark_published":
            pub_job.status = "published"
            pub_job.error_message = None
            if req.external_url:
                pub_job.external_url = req.external_url.strip()[:500]
            if req.external_video_id:
                pub_job.external_video_id = req.external_video_id.strip()[:120]
            clip.publish_status = "published"
        elif req.resolution == "retry_publish":
            pub_job.status = "failed"
            pub_job.error_message = None
            if clip.approval_status == "approved":
                clip.publish_status = "queued"
                job_type = "publish_youtube" if pub_job.platform == "youtube" else "publish_twitch"
                prefix = "publish_yt_clip_" if pub_job.platform == "youtube" else "publish_tw_clip_"
                prio = 4 if pub_job.platform == "youtube" else 5
                job = JobQueueManager.enqueue(
                    db,
                    job_type=job_type,
                    payload={"clip_id": clip.id},
                    idempotency_key=f"{prefix}{clip.id}",
                    priority=prio,
                    allow_requeue_completed=True,
                )
                enqueued_job_id = job.id
            else:
                clip.publish_status = "ready"
        elif req.resolution == "dismiss":
            pub_job.status = "dismissed"
            pub_job.error_message = "Dismissed after manual review"
            clip.publish_status = "dismissed"

        log_event(
            db,
            "INFO",
            "publish_review",
            f"Resolved PublishJob #{pub_job.id} ({pub_job.platform}) via {req.resolution}",
            {"publish_job_id": pub_job.id, "clip_id": clip.id, "resolution": req.resolution},
        )
        db.commit()
        return {
            "publish_job_id": pub_job.id,
            "clip_id": clip.id,
            "platform": pub_job.platform,
            "status": pub_job.status,
            "resolution": req.resolution,
            "enqueued_job_id": enqueued_job_id,
        }


@app.get("/api/jobs", dependencies=[Depends(require_api_auth)])
def list_jobs(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    rows = db.scalars(select(BackgroundJob).order_by(desc(BackgroundJob.created_at)).limit(100)).all()
    return [
        {
            "id": j.id,
            "job_type": j.job_type,
            "status": j.status,
            "attempts": j.attempts,
            "max_attempts": j.max_attempts,
            "worker_id": j.worker_id,
            "last_error": j.last_error,
            "created_at": j.created_at.isoformat(),
            "updated_at": j.updated_at.isoformat(),
        }
        for j in rows
    ]


@app.post("/api/jobs/{job_id}/retry", dependencies=[Depends(require_api_auth)])
def retry_job(job_id: int, db: Session = Depends(get_db)) -> dict[str, Any]:
    job = db.get(BackgroundJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    job.status = "queued"
    job.attempts = 0
    job.last_error = None
    db.commit()
    return {"job_id": job.id, "status": job.status}


@app.post("/api/worker/tick", dependencies=[Depends(require_api_auth)])
def trigger_worker_tick() -> dict[str, Any]:
    """Process one queued job synchronously (useful for single-node/dev runs)."""
    worked = run_once("api-inline-worker")
    return {"processed": worked}


class DestinationConfigRequest(BaseModel):
    stream_key: str | None = None
    enabled: bool | None = None


@app.get("/api/streaming/status", dependencies=[Depends(require_api_auth)])
async def streaming_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    ms = MultistreamManager()
    twitch = TwitchClient()
    yt_live = YouTubeLiveManager()
    restream_row = db.get(EngineSetting, "restream_stream_key")
    restream_key = restream_row.value if restream_row else ""
    return {
        "obs": await get_effective_obs_health(),
        "rtmp_ingest_url": settings.rtmp_ingest_url,
        "restream": {
            "configured": bool(restream_key),
            "rtmp_server": "rtmp://live.restream.io/live",
            "key_masked": mask_secret(restream_key),
        },
        "destinations": [d.to_dict() for d in ms.get_destinations(db)],
        "twitch": await twitch.get_channel_status(),
        "youtube_live": await yt_live.get_live_status(db),
    }


@app.post("/api/streaming/youtube/setup-dual", dependencies=[Depends(require_api_auth)])
async def setup_youtube_dual_broadcasts(
    title: str = "HLBK_24K Live Gameplay",
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Idempotently create/reuse 1 horizontal (16:9) + 1 vertical (9:16) YouTube Live broadcast."""
    if get_settings().dev_safe_mode:
        raise HTTPException(
            status_code=403,
            detail="Blocked by DEV_SAFE_MODE=true (disable DEV_SAFE_MODE to create live YouTube broadcasts)",
        )
    yt_live = YouTubeLiveManager()
    return await yt_live.ensure_dual_broadcasts(db, title_base=title)


class RestreamConfigRequest(BaseModel):
    restream_key: str
    apply_to_obs: bool = True


@app.post("/api/streaming/restream", dependencies=[Depends(require_api_auth)])
async def configure_restream_ingest(
    req: RestreamConfigRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Configure cloud Restream.io RTMP ingest (zero local FFmpeg relay required)."""
    key_clean = req.restream_key.strip()
    if not key_clean or any(c.isspace() for c in key_clean) or "://" in key_clean or len(key_clean) < 8:
        raise HTTPException(status_code=400, detail="Invalid Restream stream key")

    row = db.get(EngineSetting, "restream_stream_key")
    if not row:
        db.add(EngineSetting(key="restream_stream_key", value=key_clean))
    else:
        row.value = key_clean

    obs_applied = False
    if req.apply_to_obs:
        try:
            await dispatch_obs_command(
                "configure_rtmp",
                {"server": "rtmp://live.restream.io/live", "key": key_clean},
            )
            obs_applied = True
        except Exception:
            obs_applied = False

    log_event(db, "INFO", "multistream", f"Configured Restream cloud ingest (obs_applied={obs_applied})")
    db.commit()
    return {
        "configured": True,
        "rtmp_server": "rtmp://live.restream.io/live",
        "key_masked": mask_secret(key_clean),
        "obs_applied": obs_applied,
    }


@app.post("/api/streaming/destinations/{dest_id}", dependencies=[Depends(require_api_auth)])
def configure_streaming_destination(
    dest_id: str,
    req: DestinationConfigRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Independently configure Twitch or YouTube RTMP stream key and enabled state."""
    if dest_id not in ("twitch", "youtube", "youtube_vertical"):
        raise HTTPException(status_code=404, detail=f"Unsupported destination: {dest_id}")

    if req.stream_key is not None:
        key_clean = req.stream_key.strip()
        if not key_clean or any(c.isspace() for c in key_clean) or "://" in key_clean or len(key_clean) < 8:
            raise HTTPException(
                status_code=400,
                detail="Invalid stream key format (paste only the stream key, not an RTMP URL)",
            )
        db_key = f"{dest_id}_stream_key"
        row = db.get(EngineSetting, db_key)
        if not row:
            db.add(EngineSetting(key=db_key, value=key_clean))
        else:
            row.value = key_clean

    if req.enabled is not None:
        en_key = f"{dest_id}_rtmp_enabled"
        en_val = "true" if req.enabled else "false"
        row = db.get(EngineSetting, en_key)
        if not row:
            db.add(EngineSetting(key=en_key, value=en_val))
        else:
            row.value = en_val

    log_event(db, "INFO", "multistream", f"Updated RTMP destination configuration for {dest_id}")
    db.commit()

    ms = MultistreamManager()
    dest = next(d for d in ms.get_destinations(db) if d.id == dest_id)
    return {"updated": True, "destination": dest.to_dict()}


@app.post("/api/streaming/obs/start", dependencies=[Depends(require_api_auth)])
async def obs_start() -> dict[str, Any]:
    if get_settings().dev_safe_mode:
        raise HTTPException(
            status_code=403,
            detail="Blocked by DEV_SAFE_MODE=true (disable DEV_SAFE_MODE to start live streaming)",
        )
    try:
        return await dispatch_obs_command("start_stream")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"OBS unavailable: {exc}")


@app.post("/api/streaming/obs/stop", dependencies=[Depends(require_api_auth)])
async def obs_stop() -> dict[str, Any]:
    try:
        return await dispatch_obs_command("stop_stream")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"OBS unavailable: {exc}")


@app.websocket("/api/ws/obs-bridge")
async def obs_bridge_websocket(websocket: WebSocket) -> None:
    """Authenticated outbound WebSocket endpoint for the local Windows 11 OBS bridge."""
    auth_header = websocket.headers.get("authorization", "")
    token = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    if not token:
        token = websocket.query_params.get("token", "")

    if not obs_bridge_hub.verify_token(token):
        await websocket.close(code=1008, reason="Unauthorized OBS bridge token")
        return

    await websocket.accept()
    await obs_bridge_hub.register(websocket)
    try:
        while True:
            msg = await websocket.receive_json()
            msg_type = msg.get("type")
            if msg_type == "heartbeat":
                obs_bridge_hub.update_heartbeat(msg.get("obs", {}))
            elif msg_type == "command_result":
                req_id = str(msg.get("request_id", ""))
                if req_id:
                    obs_bridge_hub.resolve_command(req_id, msg)
    except WebSocketDisconnect:
        pass
    finally:
        await obs_bridge_hub.unregister(websocket)


@app.post("/api/settings", dependencies=[Depends(require_api_auth)])
def update_settings(req: SettingsUpdateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    updates = {}
    if req.publishing_mode in ("approval", "autonomous"):
        updates["publishing_mode"] = req.publishing_mode
    if req.auto_render is not None:
        updates["auto_render"] = "true" if req.auto_render else "false"
    if req.auto_compilation is not None:
        updates["auto_compilation"] = "true" if req.auto_compilation else "false"
    if req.auto_title_enabled is not None:
        updates["auto_title_enabled"] = "true" if req.auto_title_enabled else "false"
    if req.live_title_template is not None and req.live_title_template.strip():
        updates["live_title_template"] = req.live_title_template.strip()[:120]
    if req.live_description_template is not None and req.live_description_template.strip():
        updates["live_description_template"] = req.live_description_template.strip()[:2000]

    for k, v in updates.items():
        row = db.get(EngineSetting, k)
        if not row:
            db.add(EngineSetting(key=k, value=v))
        else:
            row.value = v
    log_event(db, "INFO", "settings", f"Updated runtime settings: {updates}")
    db.commit()
    return {"updated": updates}


@app.post("/api/storage/cleanup", dependencies=[Depends(require_api_auth)])
def cleanup_storage(db: Session = Depends(get_db)) -> dict[str, Any]:
    res = StorageManager.cleanup_temp_files(db=db, max_age_hours=0)
    db.commit()
    return res


@app.get("/api/logs", dependencies=[Depends(require_api_auth)])
def get_logs(level: str | None = None, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    stmt = select(SystemLog).order_by(desc(SystemLog.created_at)).limit(150)
    if level:
        stmt = stmt.where(SystemLog.level == level.upper())
    rows = db.scalars(stmt).all()
    return [
        {
            "id": l.id,
            "level": l.level,
            "component": l.component,
            "message": l.message,
            "details_json": l.details_json,
            "created_at": l.created_at.isoformat(),
        }
        for l in rows
    ]


_OAUTH_STATES: dict[str, float] = {}
_OAUTH_STATE_TTL_SEC = 600.0


def _prune_oauth_states() -> None:
    import time

    now = time.time()
    expired = [k for k, ts in _OAUTH_STATES.items() if now - ts > _OAUTH_STATE_TTL_SEC]
    for k in expired:
        _OAUTH_STATES.pop(k, None)


@app.get("/api/auth/twitch/login", dependencies=[Depends(require_api_auth)])
def twitch_oauth_login() -> dict[str, str]:
    """Generate a Twitch OAuth2 authorization URL with TTL-bounded CSRF state."""
    import secrets
    import time

    _prune_oauth_states()
    twitch = TwitchClient()
    if not settings.twitch_client_id:
        raise HTTPException(status_code=400, detail="TWITCH_CLIENT_ID is not configured in .env")
    state = secrets.token_urlsafe(24)
    _OAUTH_STATES[state] = time.time()
    return {
        "authorize_url": twitch.get_authorize_url(state),
        "redirect_uri": settings.twitch_redirect_uri,
    }


@app.get("/api/auth/twitch/callback")
async def twitch_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Twitch OAuth2 redirect URI callback endpoint."""
    _prune_oauth_states()
    if error:
        raise HTTPException(status_code=400, detail=f"Twitch OAuth error: {error}")
    if not state or state not in _OAUTH_STATES:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    _OAUTH_STATES.pop(state, None)
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    twitch = TwitchClient()
    token_data = await twitch.exchange_code(code)
    for k, v in (
        ("twitch_user_access_token", token_data.get("access_token", "")),
        ("twitch_user_refresh_token", token_data.get("refresh_token", "")),
    ):
        if v:
            row = db.get(EngineSetting, k)
            if not row:
                db.add(EngineSetting(key=k, value=v))
            else:
                row.value = v
    log_event(db, "INFO", "twitch_oauth", f"Twitch OAuth connected for {settings.twitch_channel}")
    db.commit()
    return {"connected": True, "channel": settings.twitch_channel, "scopes": token_data.get("scope", [])}


@app.get("/api/auth/youtube/login", dependencies=[Depends(require_api_auth)])
def youtube_oauth_login() -> dict[str, str]:
    """Generate a Google OAuth 2.0 authorization URL with TTL-bounded CSRF state."""
    import secrets
    import time

    _prune_oauth_states()
    yt = YouTubeClient()
    if not yt.settings.youtube_client_id or not yt.settings.youtube_client_secret:
        raise HTTPException(
            status_code=400,
            detail="YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET must be configured",
        )
    state = secrets.token_urlsafe(24)
    _OAUTH_STATES[state] = time.time()
    return {
        "authorize_url": yt.get_authorize_url(state),
        "redirect_uri": yt.settings.youtube_redirect_uri,
    }


@app.get("/api/auth/youtube/callback")
async def youtube_oauth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Google OAuth 2.0 redirect URI callback for YouTube Data API v3."""
    _prune_oauth_states()
    if error:
        log_event(db, "WARNING", "youtube_oauth", f"YouTube OAuth denied or failed: {error}")
        db.commit()
        raise HTTPException(status_code=400, detail=f"YouTube OAuth error: {error}")
    if not state or state not in _OAUTH_STATES:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")
    _OAUTH_STATES.pop(state, None)
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code")

    yt = YouTubeClient()
    try:
        token_data = await yt.exchange_code(code)
    except Exception as exc:
        log_event(db, "ERROR", "youtube_oauth", f"YouTube OAuth token exchange failed: {type(exc).__name__}")
        db.commit()
        raise HTTPException(status_code=502, detail="Failed to exchange Google OAuth authorization code")

    refresh_token = token_data.get("refresh_token") or yt.get_effective_refresh_token(db)
    if not refresh_token:
        raise HTTPException(
            status_code=400,
            detail="Google did not return a refresh_token; revoke app access and retry with consent",
        )

    row = db.get(EngineSetting, "youtube_refresh_token")
    if not row:
        db.add(EngineSetting(key="youtube_refresh_token", value=refresh_token))
    else:
        row.value = refresh_token

    granted_scopes = str(token_data.get("scope", "")).split()
    log_event(db, "INFO", "youtube_oauth", "YouTube OAuth 2.0 connected and refresh token stored")
    db.commit()
    return {
        "connected": True,
        "has_refresh_token": True,
        "scopes": granted_scopes,
    }


@app.get("/api/setup/status", dependencies=[Depends(require_api_auth)])
async def setup_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    """First-time setup wizard status for Twitch, YouTube, OBS, and Cloud RTMP."""
    twitch = TwitchClient()
    yt = YouTubeClient()
    yt_connected = yt.has_refresh_token(db)
    obs_health = await get_effective_obs_health()
    obs_connected = bool(obs_health.get("connected"))
    return {
        "steps": [
            {
                "id": "twitch",
                "title": f"Connect Twitch ({settings.twitch_channel})",
                "configured": twitch.is_configured,
                "required_env": ["TWITCH_CLIENT_ID", "TWITCH_CLIENT_SECRET", "TWITCH_STREAM_KEY"],
                "detail": "Connected to Helix API" if twitch.is_configured else "Add Twitch Client ID/Secret in .env",
            },
            {
                "id": "youtube",
                "title": "Connect YouTube Data API v3",
                "configured": yt_connected,
                "required_env": ["YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REDIRECT_URI"],
                "detail": "OAuth refresh token connected" if yt_connected else "Authorize via /api/auth/youtube/login or set YOUTUBE_REFRESH_TOKEN",
            },
            {
                "id": "obs",
                "title": "Connect OBS Studio & Single-RTMP Relay",
                "configured": obs_connected,
                "required_env": ["OBS_BRIDGE_TOKEN", "OBS_WS_URL", "OBS_WS_PASSWORD"],
                "detail": (
                    f"OBS connected via {obs_health.get('mode', 'local')} ({obs_health.get('fps', 0.0)} fps)"
                    if obs_connected
                    else "Start local Windows OBS Bridge (scripts/start_obs_bridge.bat) with OBS WebSocket v5 enabled"
                ),
            },
            {
                "id": "safety",
                "title": "Safe Mode & Approval Gate",
                "configured": True,
                "required_env": ["DEV_SAFE_MODE", "PUBLISHING_MODE"],
                "detail": f"DEV_SAFE_MODE={settings.dev_safe_mode} | Mode={get_runtime_setting(db, 'publishing_mode', settings.publishing_mode)}",
            },
        ]
    }


@app.post("/api/system/run-safe-e2e-test", dependencies=[Depends(require_api_auth)])
def run_safe_e2e_test(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run a guaranteed non-publishing end-to-end pipeline test with a synthetic sample clip."""
    import subprocess
    from app.services.clip_generator.renderer import render_short_9_16
    from app.services.highlight_engine.fusion import detect_highlights
    from app.services.integrations.youtube_client import generate_youtube_metadata

    sample_mp4 = Path(settings.temp_dir) / "safe_e2e_sample.mp4"
    sample_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=854x480:rate=15:duration=8",
        "-f", "lavfi", "-i", "aevalsrc='if(between(t,3,6),0.7*sin(2*PI*440*t),0.02*sin(2*PI*110*t))':d=8:s=44100",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-threads", "1",
        "-c:a", "aac", "-shortest",
        str(sample_mp4),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=60)
    if proc.returncode != 0:
        raise HTTPException(status_code=500, detail=f"Sample generation failed: {proc.stderr[-300:]}")

    analysis = detect_highlights(str(sample_mp4), game_title="Safe E2E Test", min_score=0.30)
    out_short = Path(settings.temp_dir) / "safe_e2e_short.mp4"
    out_thumb = Path(settings.temp_dir) / "safe_e2e_thumb.jpg"
    start_s = analysis.highlights[0].start_sec if analysis.highlights else 1.0
    end_s = analysis.highlights[0].end_sec if analysis.highlights else 7.0
    label = analysis.highlights[0].event_label if analysis.highlights else "Test Highlight"

    rendered = render_short_9_16(
        source_path=str(sample_mp4),
        start_sec=start_s,
        end_sec=end_s,
        output_path=str(out_short),
        thumbnail_path=str(out_thumb),
        event_label=label,
        game_title="Safe E2E Test",
    )
    meta = generate_youtube_metadata("Safe E2E Test", label, "short_9_16")
    for temp_f in (sample_mp4, out_short, out_thumb):
        temp_f.unlink(missing_ok=True)
    log_event(db, "INFO", "safe_e2e_test", "Safe E2E test completed (no external publish)")
    db.commit()

    return {
        "ok": True,
        "published_publicly": False,
        "highlights_detected": len(analysis.highlights),
        "rendered_duration_sec": rendered["duration_sec"],
        "rendered_size_bytes": rendered["file_size_bytes"],
        "twitch_cta_present": settings.mandatory_short_cta in meta["description"],
    }
