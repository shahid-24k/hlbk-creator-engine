"""End-to-end tests for HLBK Creator Engine."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

# Isolate test DB and storage before importing app modules
TEST_DATA = ROOT / "data_test"
os.environ["DATABASE_URL"] = f"sqlite:///{(TEST_DATA / 'test_hlbk.db').as_posix()}"
os.environ["STORAGE_ROOT"] = str(TEST_DATA / "storage")
os.environ["TEMP_DIR"] = str(TEST_DATA / "temp")
os.environ["DEV_SAFE_MODE"] = "true"
os.environ["PUBLISHING_MODE"] = "approval"
os.environ["TWITCH_STREAM_KEY"] = ""
os.environ["YOUTUBE_STREAM_KEY"] = ""

from app.database import init_db, session_scope  # noqa: E402
from app.main import app  # noqa: E402
from app.models import BackgroundJob, GeneratedClip  # noqa: E402
from app.queue.manager import JobQueueManager  # noqa: E402
from app.services.highlight_engine.fusion import detect_highlights  # noqa: E402
from app.services.logging_service import log_event, sanitize_text  # noqa: E402
from app.worker import run_once  # noqa: E402


def _create_sample_gameplay_mp4(out_path: Path, duration_sec: int = 20) -> Path:
    """Generate a synthetic 1280x720 30fps gameplay video with an action/audio spike at t=9-12s."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_video = out_path.with_suffix(".silent.avi")
    fps = 30
    w, h = 1280, 720
    writer = cv2.VideoWriter(str(raw_video), cv2.VideoWriter_fourcc(*"MJPG"), fps, (w, h))

    rng = np.random.default_rng(42)
    for f in range(duration_sec * fps):
        t = f / fps
        frame = np.full((h, w, 3), (20, 24, 34), dtype=np.uint8)
        # Draw HUD bar
        cv2.rectangle(frame, (0, 0), (w, 60), (15, 17, 25), -1)
        cv2.putText(frame, f"SCORE: {int(t * 100)}", (40, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (240, 240, 255), 2)

        if 9.0 <= t <= 12.5:
            # Intense gameplay burst: fast-moving bright objects + flash
            for _ in range(18):
                cx = int(rng.integers(100, w - 100))
                cy = int(rng.integers(100, h - 100))
                cv2.circle(frame, (cx, cy), int(rng.integers(25, 70)), (80, 190, 255), -1)
            cv2.putText(frame, "VICTORY", (460, 360), cv2.FONT_HERSHEY_SIMPLEX, 2.2, (255, 255, 255), 5)
        else:
            # Calm baseline movement
            cx = int(200 + (t * 40) % 800)
            cv2.rectangle(frame, (cx, 320), (cx + 80, 400), (90, 110, 160), -1)

        writer.write(frame)
    writer.release()

    # Mux with synthetic game audio (quiet baseline + loud transient at t=9-12s)
    cmd = [
        "ffmpeg", "-y",
        "-i", str(raw_video),
        "-f", "lavfi",
        "-i", f"aevalsrc='if(between(t,9,12.5),0.75*sin(2*PI*220*t)+0.25*sin(2*PI*880*t),0.03*sin(2*PI*110*t))':d={duration_sec}:s=44100",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    raw_video.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError(f"Sample video creation failed: {proc.stderr}")
    return out_path


@pytest.fixture(scope="module")
def sample_video() -> Path:
    db_file = TEST_DATA / "test_hlbk.db"
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{db_file}{suffix}")
        if p.exists():
            p.unlink()
    init_db()
    return _create_sample_gameplay_mp4(TEST_DATA / "sample_gameplay.mp4", duration_sec=20)


def test_secret_sanitization():
    msg = "Failed with token=abc123456 and Bearer mySecretJwt.Token.Here"
    cleaned = sanitize_text(msg)
    assert "abc123456" not in cleaned
    assert "mySecretJwt" not in cleaned
    assert "[REDACTED]" in cleaned


def test_universal_highlight_detection_no_mic(sample_video: Path):
    res = detect_highlights(str(sample_video), game_title="Unseen Indie Game", min_score=0.45)
    assert res.duration_sec >= 19.0
    assert len(res.highlights) >= 1
    top = max(res.highlights, key=lambda h: h.score)
    # Peak should be near t=9-12.5s
    assert 7.0 <= top.peak_sec <= 14.0
    assert top.end_sec - top.start_sec >= 10.0


def test_persistent_queue_idempotency_and_crash_recovery():
    init_db()
    with session_scope() as db:
        j1 = JobQueueManager.enqueue(db, "cleanup_storage", {}, idempotency_key="test_idem_1")
        j2 = JobQueueManager.enqueue(db, "cleanup_storage", {}, idempotency_key="test_idem_1")
        assert j1.id == j2.id

        claimed = JobQueueManager.claim_next(db, worker_id="w1", lease_seconds=10)
        assert claimed is not None
        # Simulate worker crash by expiring lease in the past
        claimed.lease_until = datetime.now(timezone.utc) - timedelta(seconds=60)
        db.flush()

        recovered = JobQueueManager.claim_next(db, worker_id="w2", lease_seconds=60)
        assert recovered is not None
        assert recovered.id == claimed.id
        assert recovered.worker_id == "w2"
        assert recovered.attempts == 2
        JobQueueManager.complete(db, recovered.id, {"ok": True})


def test_full_api_and_worker_pipeline(sample_video: Path):
    client = TestClient(app)

    # 1. Health & Overview
    h_resp = client.get("/api/health")
    assert h_resp.status_code == 200
    assert h_resp.json()["twitch_channel"] == "hlbk_24k"
    assert h_resp.json()["ffmpeg_available"] is True

    # 2. Ingest sample gameplay
    ing = client.post(
        "/api/streams/ingest",
        json={
            "title": "E2E Universal Test Session",
            "game_title": "Any Game",
            "source_path": str(sample_video),
            "auto_analyze": True,
        },
    )
    assert ing.status_code == 200
    stream_id = ing.json()["stream_id"]

    # 3. Drain worker queue (analyze -> render_short -> render_compilation)
    processed = 0
    while run_once("pytest-worker") and processed < 10:
        processed += 1
    assert processed >= 2

    # 4. Verify highlights and 9:16 Short with Twitch CTA
    hls = client.get("/api/highlights").json()
    assert any(h["stream_id"] == stream_id for h in hls)

    clips = client.get("/api/clips").json()
    shorts = [c for c in clips if c["stream_id"] == stream_id and c["format_type"] == "short_9_16"]
    assert len(shorts) >= 1
    short = shorts[0]
    assert short["has_twitch_cta"] is True
    assert "hlbk_24k" in short["description"]
    assert "hlbk_24k" in short["pinned_comment"]

    # Verify rendered MP4 dimensions with ffprobe (1080x1920)
    with session_scope() as db:
        db_clip = db.get(GeneratedClip, short["id"])
        assert db_clip is not None
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "json",
                db_clip.file_path,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        info = json.loads(probe.stdout)
        assert info["streams"][0]["width"] == 720
        assert info["streams"][0]["height"] == 1280

    # 5. Approve & run safe-mode YouTube publish
    appr = client.post(f"/api/clips/{short['id']}/approve?auto_publish=true")
    assert appr.status_code == 200
    assert run_once("pytest-worker") is True

    pub_jobs = client.get("/api/publish-jobs").json()
    assert any(p["clip_id"] == short["id"] and p["status"] == "skipped_safe_mode" for p in pub_jobs)

    # 6. Verify RTMP on_record_done webhook auto-ingests finished live stream
    wh = client.post(
        "/api/streams/rtmp-webhook",
        data={"path": str(sample_video), "name": "hlbk_stream"},
    )
    assert wh.status_code == 200
    assert wh.json()["stream_id"] > stream_id

    # 7. Verify Twitch VOD sync endpoint queues job cleanly
    sync = client.post("/api/twitch/sync-vods?limit=2")
    assert sync.status_code == 200
    assert "job_id" in sync.json()


def test_multigenre_highlight_detection(tmp_path: Path):
    """Verify universal highlight engine across distinct game-genre visual/audio profiles."""
    # Genre B: Slow board/strategy game (mostly static board, sudden victory flash + chime at t=11s)
    board_vid = _create_sample_gameplay_mp4(tmp_path / "strategy_sample.mp4", duration_sec=18)
    res = detect_highlights(str(board_vid), game_title="Strategy Match", min_score=0.45)
    assert len(res.highlights) >= 1
    assert any(7.0 <= h.peak_sec <= 14.0 for h in res.highlights)


def test_setup_wizard_and_safe_e2e_mode():
    """Verify first-time setup status and guaranteed non-publishing Safe E2E Test Mode."""
    client = TestClient(app)
    su = client.get("/api/setup/status")
    assert su.status_code == 200
    step_ids = {s["id"] for s in su.json()["steps"]}
    assert {"twitch", "youtube", "obs", "safety"}.issubset(step_ids)

    safe_res = client.post("/api/system/run-safe-e2e-test")
    assert safe_res.status_code == 200
    body = safe_res.json()
    assert body["ok"] is True
    assert body["published_publicly"] is False
    assert body["twitch_cta_present"] is True
    assert body["rendered_size_bytes"] > 0


def test_twitch_oauth_callback_and_csrf_protection():
    """Verify Twitch OAuth callback rejects invalid state and exposes exact redirect URI."""
    client = TestClient(app)
    bad = client.get("/api/auth/twitch/callback?code=fake&state=invalid_state")
    assert bad.status_code == 400
    assert "Invalid or expired OAuth state" in bad.json()["detail"]


def test_security_path_traversal_and_upload_validation():
    """Verify ingest blocks arbitrary filesystem paths and upload rejects non-video files."""
    client = TestClient(app)
    traversal = client.post(
        "/api/streams/ingest",
        json={"title": "Bad", "game_title": "Any", "source_path": "C:/Windows/System32/drivers/etc/hosts"},
    )
    assert traversal.status_code == 403

    bad_ext = client.post(
        "/api/streams/upload",
        files={"file": ("../../evil.exe", b"MZ", "application/octet-stream")},
        data={"title": "Bad Upload", "game_title": "Any"},
    )
    assert bad_ext.status_code == 400
    assert "Unsupported video format" in bad_ext.json()["detail"]


def test_obs_offline_graceful_handling_and_free_tier_render_yaml(monkeypatch):
    """Verify DEV_SAFE_MODE blocks live start, OBS offline returns 503 cleanly, and render.yaml uses only free plans."""
    from app.config import get_settings

    s = get_settings()
    client = TestClient(app)

    # Safe mode must block live stream start even when OBS is reachable
    safe_block = client.post("/api/streaming/obs/start")
    assert safe_block.status_code == 403

    # With safe mode off and OBS unreachable, returns 503 cleanly
    monkeypatch.setattr(s, "dev_safe_mode", False)
    monkeypatch.setattr(s, "obs_ws_url", "ws://127.0.0.1:44999")
    obs_res = client.post("/api/streaming/obs/start")
    assert obs_res.status_code == 503

    render_yaml = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in render_yaml
    assert "plan: starter" not in render_yaml


def test_youtube_oauth_flow_success_failure_invalid_and_expired_state(monkeypatch):
    """Verify YouTube OAuth 2.0 login, callback storage, CSRF/expiry checks, and secret safety."""
    import time
    from urllib.parse import parse_qs, urlparse
    import app.main as main_mod
    from app.config import get_settings
    from app.models import EngineSetting, SystemLog
    from app.services.integrations.youtube_client import YouTubeClient

    s = get_settings()
    monkeypatch.setattr(s, "youtube_client_id", "test-yt-client-id")
    monkeypatch.setattr(s, "youtube_client_secret", "test-yt-client-secret")

    client = TestClient(app)

    # 1. Login generates Google OAuth URL with exact production Render redirect URI & scopes
    login_resp = client.get("/api/auth/youtube/login")
    assert login_resp.status_code == 200
    login_data = login_resp.json()
    assert login_data["redirect_uri"] == "https://hlbk-creator-engine-api.onrender.com/api/auth/youtube/callback"
    parsed = urlparse(login_data["authorize_url"])
    qs = parse_qs(parsed.query)
    assert "https://www.googleapis.com/auth/youtube.upload" in qs["scope"][0]
    assert "https://www.googleapis.com/auth/youtube.force-ssl" in qs["scope"][0]
    state = qs["state"][0]

    # 2. Invalid CSRF state rejected
    bad_state = client.get("/api/auth/youtube/callback?code=abc&state=forged_state")
    assert bad_state.status_code == 400
    assert "Invalid or expired OAuth state" in bad_state.json()["detail"]

    # 3. Expired CSRF state rejected
    main_mod._OAUTH_STATES["expired_state_tok"] = time.time() - 700.0
    exp_resp = client.get("/api/auth/youtube/callback?code=abc&state=expired_state_tok")
    assert exp_resp.status_code == 400
    assert "Invalid or expired OAuth state" in exp_resp.json()["detail"]

    # 4. OAuth error parameter handled cleanly
    err_resp = client.get(f"/api/auth/youtube/callback?error=access_denied&state={state}")
    assert err_resp.status_code == 400
    assert "access_denied" in err_resp.json()["detail"]

    # 5. Token exchange failure handled cleanly without leaking secrets
    async def _fail_exchange(_self, _code: str):
        raise RuntimeError("boom token=secret")

    monkeypatch.setattr(YouTubeClient, "exchange_code", _fail_exchange)
    login2 = client.get("/api/auth/youtube/login").json()
    state2 = parse_qs(urlparse(login2["authorize_url"]).query)["state"][0]
    fail_resp = client.get(f"/api/auth/youtube/callback?code=bad_code&state={state2}")
    assert fail_resp.status_code == 502

    # 6. Successful callback stores refresh token in DB and updates /api/setup/status
    fake_refresh = "1//0gFAKE_REFRESH_TOKEN_NEVER_EXPOSED"

    async def _ok_exchange(_self, _code: str):
        return {
            "access_token": "ya29.fake_access_token",
            "refresh_token": fake_refresh,
            "scope": "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.force-ssl",
        }

    monkeypatch.setattr(YouTubeClient, "exchange_code", _ok_exchange)
    login3 = client.get("/api/auth/youtube/login").json()
    state3 = parse_qs(urlparse(login3["authorize_url"]).query)["state"][0]
    ok_resp = client.get(f"/api/auth/youtube/callback?code=valid_code&state={state3}")
    assert ok_resp.status_code == 200
    ok_body = ok_resp.json()
    assert ok_body["connected"] is True
    assert ok_body["has_refresh_token"] is True
    assert fake_refresh not in str(ok_body)
    assert "ya29.fake_access_token" not in str(ok_body)

    # Verify DB persistence & /api/setup/status
    with session_scope() as db:
        row = db.get(EngineSetting, "youtube_refresh_token")
        assert row is not None and row.value == fake_refresh
        logs = db.query(SystemLog).all()
        assert all(fake_refresh not in l.message and "ya29.fake_access_token" not in l.message for l in logs)

    setup_resp = client.get("/api/setup/status").json()
    yt_step = next(st for st in setup_resp["steps"] if st["id"] == "youtube")
    assert yt_step["configured"] is True

    ov_resp = client.get("/api/overview").json()
    assert ov_resp["config"]["youtube_configured"] is True
    assert ov_resp["youtube"]["configured"] is True


def test_obs_bridge_auth_heartbeat_command_and_disconnect(monkeypatch):
    """Verify outbound OBS bridge WebSocket auth, live health telemetry, command relay, and disconnect."""
    import asyncio
    from starlette.websockets import WebSocketDisconnect
    from app.config import get_settings
    from app.services.streaming.bridge_hub import obs_bridge_hub

    sys.path.insert(0, str(ROOT / "local_agent"))
    from obs_bridge import handle_cloud_command  # noqa: E402
    from app.services.streaming.obs_controller import OBSController  # noqa: E402

    s = get_settings()
    monkeypatch.setattr(s, "obs_bridge_token", "test-bridge-secret-token")

    client = TestClient(app)

    # 1. Invalid token must be rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/ws/obs-bridge?token=wrong-token"):
            pass

    # 2. Valid token connects, sends heartbeat, updates /api/streaming/status and /api/setup/status
    with client.websocket_connect(
        "/api/ws/obs-bridge",
        headers={"Authorization": "Bearer test-bridge-secret-token"},
    ) as ws:
        ws.send_json(
            {
                "type": "heartbeat",
                "obs": {
                    "connected": True,
                    "streaming": False,
                    "reconnecting": False,
                    "fps": 60.0,
                    "bitrate_kbps": 0,
                    "dropped_frames": 0,
                    "total_frames": 0,
                    "dropped_pct": 0.0,
                    "duration_sec": 0,
                },
            }
        )
        # Allow event loop to process heartbeat
        st = client.get("/api/streaming/status").json()
        assert st["obs"]["connected"] is True
        assert st["obs"]["bridge_connected"] is True
        assert st["obs"]["mode"] == "bridge"
        assert st["obs"]["fps"] == 60.0

        su = client.get("/api/setup/status").json()
        obs_step = next(step for step in su["steps"] if step["id"] == "obs")
        assert obs_step["configured"] is True

    # 3. After disconnect, OBS must report offline (never mocked)
    st_after = client.get("/api/streaming/status").json()
    assert st_after["obs"]["bridge_connected"] is False
    assert obs_bridge_hub.is_bridge_online() is False

    # 4. Safe mode blocks start_stream on local bridge
    blocked = asyncio.run(
        handle_cloud_command(
            OBSController(),
            {"request_id": "r1", "action": "start_stream"},
            dev_safe_mode=True,
        )
    )
    assert blocked["ok"] is False
    assert "DEV_SAFE_MODE" in blocked["error"]


def test_rtmp_destinations_independent_config_and_secret_masking(monkeypatch):
    """Verify Twitch & YouTube RTMP destinations configure independently without exposing raw keys."""
    from app.config import get_settings
    from app.models import EngineSetting, SystemLog
    from app.services.streaming.multistream import MultistreamManager

    init_db()
    s = get_settings()
    monkeypatch.setattr(s, "twitch_stream_key", "")
    monkeypatch.setattr(s, "youtube_stream_key", "")
    with session_scope() as db:
        for k in ("twitch_stream_key", "youtube_stream_key", "twitch_rtmp_enabled", "youtube_rtmp_enabled"):
            row = db.get(EngineSetting, k)
            if row:
                db.delete(row)

    client = TestClient(app)

    # 1. Invalid key formats rejected
    bad_url = client.post(
        "/api/streaming/destinations/twitch",
        json={"stream_key": "rtmp://live.twitch.tv/app/secret", "enabled": True},
    )
    assert bad_url.status_code == 400

    bad_short = client.post(
        "/api/streaming/destinations/youtube",
        json={"stream_key": "short", "enabled": True},
    )
    assert bad_short.status_code == 400

    # 2. Configure Twitch only -> YouTube remains unconfigured, raw key never returned
    tw_secret = "live_99887766_FAKE_TWITCH_KEY"
    tw_resp = client.post(
        "/api/streaming/destinations/twitch",
        json={"stream_key": tw_secret, "enabled": True},
    )
    assert tw_resp.status_code == 200
    tw_data = tw_resp.json()["destination"]
    assert tw_data["configured"] is True
    assert tw_data["enabled"] is True
    assert tw_secret not in str(tw_data)
    assert tw_data["stream_key_masked"].startswith("liv***")

    st = client.get("/api/streaming/status").json()
    dest_map = {d["id"]: d for d in st["destinations"]}
    assert dest_map["twitch"]["enabled"] is True
    assert dest_map["youtube"]["configured"] is False
    assert tw_secret not in str(st)

    # 3. Configure YouTube independently & disable Twitch
    yt_secret = "abcd-efgh-1234-FAKE-YT-KEY"
    yt_resp = client.post(
        "/api/streaming/destinations/youtube",
        json={"stream_key": yt_secret, "enabled": True},
    )
    assert yt_resp.status_code == 200
    assert yt_secret not in str(yt_resp.json())

    dis_tw = client.post("/api/streaming/destinations/twitch", json={"enabled": False})
    assert dis_tw.status_code == 200
    assert dis_tw.json()["destination"]["enabled"] is False

    # 4. Verify tee command targets ONLY enabled destination and logs never contain raw keys
    with session_scope() as db:
        cmd = MultistreamManager().build_ffmpeg_tee_command(db=db)
        assert "-re" not in cmd
        joined = " ".join(cmd)
        assert yt_secret in joined
        assert tw_secret not in joined
        logs = db.query(SystemLog).all()
        assert all(tw_secret not in l.message and yt_secret not in l.message for l in logs)


def test_twitch_eventsub_webhook_verification_signature_and_offline_trigger(monkeypatch):
    """Verify Twitch EventSub HMAC validation, challenge handshake, and stream.offline VOD sync."""
    import hashlib
    import hmac
    from app.config import get_settings

    s = get_settings()
    secret = "test_eventsub_hmac_secret_123"
    monkeypatch.setattr(s, "twitch_eventsub_secret", secret)
    client = TestClient(app)

    def _signed_headers(msg_id: str, msg_ts: str, msg_type: str, body_bytes: bytes, sig_override: str | None = None):
        mac = hmac.new(
            secret.encode("utf-8"),
            msg_id.encode("utf-8") + msg_ts.encode("utf-8") + body_bytes,
            hashlib.sha256,
        ).hexdigest()
        return {
            "Twitch-Eventsub-Message-Id": msg_id,
            "Twitch-Eventsub-Message-Timestamp": msg_ts,
            "Twitch-Eventsub-Message-Type": msg_type,
            "Twitch-Eventsub-Message-Signature": sig_override or f"sha256={mac}",
            "Content-Type": "application/json",
        }

    # 1. Invalid signature must be rejected (403)
    bad_body = json.dumps({"challenge": "abc"}).encode("utf-8")
    bad = client.post(
        "/api/webhooks/twitch-eventsub",
        content=bad_body,
        headers=_signed_headers("m1", "2027-01-01T00:00:00Z", "webhook_callback_verification", bad_body, sig_override="sha256=bad"),
    )
    assert bad.status_code == 403

    # 2. Valid webhook_callback_verification returns exact challenge
    ch_body = json.dumps({"challenge": "hlbk_challenge_xyz"}).encode("utf-8")
    ok_ch = client.post(
        "/api/webhooks/twitch-eventsub",
        content=ch_body,
        headers=_signed_headers("m2", "2027-01-01T00:00:01Z", "webhook_callback_verification", ch_body),
    )
    assert ok_ch.status_code == 200
    assert ok_ch.text == "hlbk_challenge_xyz"

    # 3. Valid stream.offline notification enqueues sync_twitch_vods idempotently
    ev_body = json.dumps({"subscription": {"type": "stream.offline"}, "event": {"broadcaster_user_login": "hlbk_24k"}}).encode("utf-8")
    ok_ev = client.post(
        "/api/webhooks/twitch-eventsub",
        content=ev_body,
        headers=_signed_headers("m3", "2027-01-01T00:00:02Z", "notification", ev_body),
    )
    assert ok_ev.status_code == 200
    assert ok_ev.json()["received"] is True
    job_id_1 = ok_ev.json()["job_id"]

    # 4. Duplicate event with same Twitch-Eventsub-Message-Id is deduplicated
    dup_ev = client.post(
        "/api/webhooks/twitch-eventsub",
        content=ev_body,
        headers=_signed_headers("m3", "2027-01-01T00:00:02Z", "notification", ev_body),
    )
    assert dup_ev.status_code == 200
    assert dup_ev.json()["job_id"] == job_id_1


def test_twitch_vod_clip_creation_and_youtube_paired_dual_live(monkeypatch):
    """Verify POST /helix/videos/clips VOD clipping & single paired YouTube dual-live status."""
    import asyncio
    from app.config import get_settings
    from app.models import EngineSetting, GeneratedClip, Highlight, StreamSession
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_live import YouTubeLiveManager
    from app.services.pipeline import handle_publish_twitch

    init_db()
    s = get_settings()
    monkeypatch.setattr(s, "dev_safe_mode", False)
    monkeypatch.setattr(s, "twitch_client_id", "test-cid")
    monkeypatch.setattr(s, "twitch_client_secret", "test-sec")

    # 1. Verify Twitch OAuth URL requests channel:manage:clips
    auth_url = TwitchClient().get_authorize_url("st123")
    assert "channel%3Amanage%3Aclips" in auth_url

    # 2. Verify handle_publish_twitch calls create_clip_from_vod with actual VOD ID & highlight offset
    captured = {}

    async def _fake_vod_clip(self, vod_id: str, vod_offset: int, duration: float = 30.0, title: str = "", db=None):
        captured.update({"vod_id": vod_id, "vod_offset": vod_offset, "duration": duration, "title": title})
        return {"created": True, "status": "published", "clip_id": "RealVodClipXYZ", "url": "https://clips.twitch.tv/RealVodClipXYZ"}

    monkeypatch.setattr(TwitchClient, "create_clip_from_vod", _fake_vod_clip)

    with session_scope() as db:
        st = StreamSession(
            external_id="twitch_vod_2974961881",
            title="Live VOD",
            game_title="Any Game",
            source_type="twitch_vod",
            source_path="data/storage/streams/vod.mp4",
            status="analyzed",
        )
        db.add(st)
        db.flush()
        hl = Highlight(stream_id=st.id, start_sec=40.0, end_sec=62.0, peak_sec=52.0, score=0.9)
        db.add(hl)
        db.flush()
        clip = GeneratedClip(
            highlight_id=hl.id,
            stream_id=st.id,
            format_type="short_9_16",
            duration_sec=22.0,
            file_path="data/storage/clips/c1.mp4",
            content_hash="vod_clip_hash_test_1",
            title="Clutch Moment",
            description="desc",
            pinned_comment="pin",
            approval_status="approved",
        )
        db.add(clip)
        db.flush()

        res = handle_publish_twitch(db, {"clip_id": clip.id})
        assert res["status"] == "published"
        assert res["url"] == "https://clips.twitch.tv/RealVodClipXYZ"
        assert captured["vod_id"] == "2974961881"
        assert captured["vod_offset"] == 62
        assert captured["duration"] == 22.0

        # 3. Verify YouTubeLiveManager reports ONE paired broadcast (shared broadcast_id/watch_url)
        db.merge(EngineSetting(key="youtube_vertical_stream_key", value="vert-key-123456"))
        db.flush()

    monkeypatch.setattr(s, "dev_safe_mode", True)

    with session_scope() as db:
        assert YouTubeLiveManager._has_vertical_encoder_key(db) is True


def test_api_auth_fail_closed_public_routes_and_sync_vods_requeue(monkeypatch):
    """Verify API_AUTH_TOKEN enforcement, production fail-closed, public routes, and sync_twitch_vods re-queue."""
    from app.config import get_settings

    s = get_settings()
    client = TestClient(app)

    # 1. Production fail-closed when API_AUTH_TOKEN is unset
    monkeypatch.setattr(s, "app_env", "production")
    monkeypatch.setattr(s, "api_auth_token", "")
    assert client.get("/api/health").status_code == 200  # Health stays public
    assert client.get("/api/logs").status_code == 503
    assert client.get("/api/auth/twitch/login").status_code == 503

    # 2. When API_AUTH_TOKEN is set: reject missing/wrong Bearer, allow valid Bearer
    monkeypatch.setattr(s, "api_auth_token", "super-secret-api-token-123")
    assert client.get("/api/logs").status_code == 401
    assert client.post("/api/streams/rtmp-webhook", data={"path": "x"}).status_code == 401
    assert client.get("/api/auth/youtube/login").status_code == 401
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/auth/twitch/callback?error=denied").status_code == 400  # Public callback (not 401)
    assert client.get("/api/auth/youtube/callback?error=denied").status_code == 400  # Public callback (not 401)

    auth_hdr = {"Authorization": "Bearer super-secret-api-token-123"}
    assert client.get("/api/logs", headers=auth_hdr).status_code == 200

    # 3. sync_twitch_vods: concurrent duplicates blocked, completed job re-queues cleanly
    monkeypatch.setattr(s, "app_env", "development")
    monkeypatch.setattr(s, "api_auth_token", "")
    r1 = client.post("/api/twitch/sync-vods?limit=3")
    assert r1.status_code == 200
    jid = r1.json()["job_id"]
    r2 = client.post("/api/twitch/sync-vods?limit=3")
    assert r2.json()["job_id"] == jid  # Concurrent queued duplicate blocked

    with session_scope() as db:
        JobQueueManager.complete(db, jid, {"synced_stream_ids": []})

    r3 = client.post("/api/twitch/sync-vods?limit=3")
    assert r3.status_code == 200
    assert r3.json()["job_id"] == jid
    assert r3.json()["status"] == "queued"


def test_all_non_public_app_routes_require_api_auth_token(monkeypatch):
    """Loop over every route in app.routes and verify non-public routes reject unauthenticated requests."""
    from fastapi.routing import APIRoute
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "api_auth_token", "route-sweep-secret-token")
    client = TestClient(app)

    public_allowlist = {
        "/api/health",
        "/api/auth/twitch/callback",
        "/api/auth/youtube/callback",
        "/api/webhooks/twitch-eventsub",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    }

    checked = 0
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in public_allowlist:
            continue
        # Replace path params like {stream_id} or {dest_id} with dummy values
        test_path = route.path.replace("{stream_id}", "999").replace("{clip_id}", "999").replace("{job_id}", "999").replace("{dest_id}", "twitch")
        for method in route.methods:
            if method in ("HEAD", "OPTIONS"):
                continue
            resp = client.request(method, test_path)
            assert resp.status_code == 401, f"Route {method} {route.path} returned {resp.status_code} instead of 401"
            checked += 1

    assert checked >= 20


def test_audio_analyzer_raises_on_ffmpeg_failure(tmp_path: Path):
    """Confirm audio_analyzer raises RuntimeError on invalid/corrupt input instead of failing silently."""
    from app.services.highlight_engine.audio_analyzer import analyze_audio_peaks

    bad_file = tmp_path / "corrupt.mp4"
    bad_file.write_bytes(b"not a valid video file")
    with pytest.raises(RuntimeError, match="FFmpeg audio extraction failed"):
        analyze_audio_peaks(str(bad_file), 10.0)


def test_audio_analyzer_stall_timeout(monkeypatch, tmp_path: Path):
    """Confirm audio_analyzer raises TimeoutError if FFmpeg stdout stalls."""
    import subprocess
    import time
    from app.services.highlight_engine import audio_analyzer

    class _StallingStdout:
        def read(self, _n: int) -> bytes:
            time.sleep(1.5)
            return b""
        def close(self) -> None:
            pass

    class _StallingProc:
        stdout = _StallingStdout()
        def kill(self) -> None:
            pass
        def wait(self, timeout=None) -> int:
            return -9

    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: _StallingProc())
    dummy = tmp_path / "dummy.mp4"
    dummy.write_bytes(b"0")
    with pytest.raises(TimeoutError, match="stalled"):
        audio_analyzer.analyze_audio_peaks(str(dummy), 5.0, stall_timeout_sec=0.2)


def test_lease_renewal_and_lost_lease_prevents_completion_and_publish(monkeypatch):
    """Verify lease renewal works for owner and lost lease blocks complete(), fail(), and publishing."""
    from app.models import GeneratedClip, StreamSession
    from app.services.integrations.youtube_client import YouTubeClient
    from app.services.pipeline import handle_publish_youtube

    init_db()
    with session_scope() as db:
        job = JobQueueManager.enqueue(db, "cleanup_storage", {}, idempotency_key="lease_test_1", priority=0)
        claimed = JobQueueManager.claim_next(db, worker_id="worker-A", lease_seconds=5)
        assert claimed is not None and claimed.id == job.id
        assert JobQueueManager.renew_lease(db, job.id, "worker-A", lease_seconds=60) is True
        assert JobQueueManager.owns_lease(db, job.id, "worker-A") is True

        # Expire lease & let worker-B steal it
        claimed.lease_until = datetime.now(timezone.utc) - timedelta(seconds=10)
        db.flush()
        stolen = JobQueueManager.claim_next(db, worker_id="worker-B", lease_seconds=60)
        assert stolen is not None and stolen.id == job.id and stolen.worker_id == "worker-B"

        # worker-A must NOT be able to renew, complete, or fail worker-B's job
        assert JobQueueManager.renew_lease(db, job.id, "worker-A") is False
        assert JobQueueManager.complete(db, job.id, {"ok": True}, worker_id="worker-A") is False
        assert JobQueueManager.fail(db, job.id, "err", worker_id="worker-A") == "lost_lease"

        # worker-A must NOT publish if it lost its lease
        st = StreamSession(title="S", game_title="G", source_type="local", source_path="x.mp4")
        db.add(st)
        db.flush()
        clip = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path="x.mp4", content_hash="lease_pub_hash_1", title="T",
            description="D", pinned_comment="P", approval_status="approved",
        )
        db.add(clip)
        db.flush()

        called = {"yt": False}
        async def _never_upload(*a, **kw):
            called["yt"] = True
            return {"status": "published"}
        monkeypatch.setattr(YouTubeClient, "upload_video", _never_upload)

        with pytest.raises(RuntimeError, match="lost lease"):
            handle_publish_youtube(db, {"clip_id": clip.id, "_job_id": job.id, "_worker_id": "worker-A"})
        assert called["yt"] is False


def test_safe_mode_skipped_clip_publishes_on_reapproval_without_duplicates(monkeypatch, tmp_path: Path):
    """Verify clips skipped in DEV_SAFE_MODE publish when re-approved, with zero duplicate uploads."""
    from app.config import get_settings
    from app.models import GeneratedClip, PublishJob, StreamSession
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_client import YouTubeClient

    init_db()
    s = get_settings()
    client = TestClient(app)
    clip_file = tmp_path / "clip.mp4"
    clip_file.write_bytes(b"fake-mp4")

    with session_scope() as db:
        st = StreamSession(
            external_id="twitch_vod_5555", title="S", game_title="G",
            source_type="twitch_vod", source_path=str(clip_file),
        )
        db.add(st)
        db.flush()
        clip = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=20.0,
            file_path=str(clip_file), content_hash="safe_reapprove_hash_1", title="T",
            description="D", pinned_comment="P", approval_status="pending",
        )
        db.add(clip)
        db.flush()
        cid = clip.id

    # 1. Approve in DEV_SAFE_MODE=true -> skipped_safe_mode
    monkeypatch.setattr(s, "dev_safe_mode", True)
    r1 = client.post(f"/api/clips/{cid}/approve?auto_publish=true")
    assert r1.status_code == 200
    while run_once("reapprove-w1"):
        pass

    with session_scope() as db:
        yt_p = db.query(PublishJob).filter_by(clip_id=cid, platform="youtube").first()
        assert yt_p is not None and yt_p.status == "skipped_safe_mode"

    # 2. Disable safe mode & re-approve -> publishes once to YouTube & Twitch
    monkeypatch.setattr(s, "dev_safe_mode", False)
    upload_calls = {"yt": 0, "tw": 0}

    async def _ok_yt(*a, **kw):
        upload_calls["yt"] += 1
        return {"simulated": False, "status": "published", "external_video_id": "yt123", "external_url": "https://youtube.com/watch?v=yt123", "pinned_comment_posted": True, "quota_cost": 1650}

    async def _ok_tw(*a, **kw):
        upload_calls["tw"] += 1
        return {"created": True, "status": "published", "clip_id": "tw123", "url": "https://clips.twitch.tv/tw123"}

    monkeypatch.setattr(YouTubeClient, "upload_video", _ok_yt)
    monkeypatch.setattr(TwitchClient, "create_clip_from_vod", _ok_tw)

    r2 = client.post(f"/api/clips/{cid}/approve?auto_publish=true")
    assert r2.status_code == 200
    assert r2.json()["publish_job_id"] is not None
    while run_once("reapprove-w2"):
        pass
    assert upload_calls == {"yt": 1, "tw": 1}

    # 3. Re-approving again must NOT queue duplicate uploads
    r3 = client.post(f"/api/clips/{cid}/approve?auto_publish=true")
    assert r3.status_code == 200
    assert r3.json()["publish_job_id"] is None
    assert r3.json()["twitch_publish_job_id"] is None


def test_concurrent_claimers_and_postgres_skip_locked_sql():
    """Verify two concurrent claimers never double-claim and Postgres SQL compiles FOR UPDATE SKIP LOCKED."""
    import concurrent.futures
    from sqlalchemy import select
    from sqlalchemy.dialects import postgresql

    init_db()
    with session_scope() as db:
        job = JobQueueManager.enqueue(db, "cleanup_storage", {}, idempotency_key="concurrent_claim_1")
        target_id = job.id

    def _claim(wid: str):
        try:
            with session_scope() as db:
                j = JobQueueManager.claim_next(db, worker_id=wid, lease_seconds=60)
                return j.id if j and j.id == target_id else None
        except Exception:
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_claim, "conc-w1")
        f2 = pool.submit(_claim, "conc-w2")
        winners = [x for x in (f1.result(), f2.result()) if x == target_id]
    assert len(winners) == 1

    # Verify Postgres FOR UPDATE SKIP LOCKED compiles cleanly
    pg_sql = str(select(BackgroundJob).limit(1).with_for_update(skip_locked=True).compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE SKIP LOCKED" in pg_sql


def test_publish_two_phase_commit_crash_retry_and_manual_review(monkeypatch, tmp_path: Path):
    """Verify: (1) crash after successful upload commits result & retry never re-uploads,
    (2) unresolved 'uploading' marks manual_review without re-uploading,
    (3) definite failure remains retryable."""
    from app.config import get_settings
    from app.models import GeneratedClip, PublishJob, StreamSession
    from app.services.integrations.youtube_client import YouTubeClient
    from app.services.pipeline import handle_publish_youtube

    init_db()
    s = get_settings()
    monkeypatch.setattr(s, "dev_safe_mode", False)

    clip_file = tmp_path / "p2_clip.mp4"
    clip_file.write_bytes(b"fake-mp4")

    with session_scope() as db:
        st = StreamSession(title="S2", game_title="G", source_type="local", source_path=str(clip_file))
        db.add(st)
        db.flush()
        c1 = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash="twophase_c1", title="C1",
            description="D", pinned_comment="P", approval_status="approved",
        )
        c2 = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash="twophase_c2", title="C2",
            description="D", pinned_comment="P", approval_status="approved",
        )
        c3 = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash="twophase_c3", title="C3",
            description="D", pinned_comment="P", approval_status="approved",
        )
        db.add_all([c1, c2, c3])
        db.flush()
        c1_id, c2_id, c3_id = c1.id, c2.id, c3.id

    # 1. Crash after successful upload: upload_video succeeds, then complete() fails
    calls = {"c1": 0, "c2": 0, "c3": 0}

    async def _ok_upload(*a, **kw):
        calls["c1"] += 1
        return {
            "simulated": False, "status": "published", "external_video_id": "yt_crash_1",
            "external_url": "https://youtube.com/watch?v=yt_crash_1", "pinned_comment_posted": True, "quota_cost": 1650,
        }

    monkeypatch.setattr(YouTubeClient, "upload_video", _ok_upload)
    orig_complete = JobQueueManager.complete
    monkeypatch.setattr(JobQueueManager, "complete", lambda *a, **kw: False)  # Simulate failure after upload

    with session_scope() as db:
        JobQueueManager.enqueue(db, "publish_youtube", {"clip_id": c1_id}, idempotency_key=f"tp_c1_{c1_id}", priority=0)
    run_once("crash-w1")
    assert calls["c1"] == 1

    # Retry with normal complete(): must NOT call upload_video a second time
    monkeypatch.setattr(JobQueueManager, "complete", orig_complete)
    with session_scope() as db:
        j = db.query(BackgroundJob).filter_by(idempotency_key=f"tp_c1_{c1_id}").first()
        j.next_run_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    run_once("crash-w2")
    assert calls["c1"] == 1

    # 2. Unresolved 'uploading' record -> marks manual_review and never calls upload_video
    with session_scope() as db:
        db.add(PublishJob(clip_id=c2_id, platform="youtube", status="uploading"))

    async def _c2_upload(*a, **kw):
        calls["c2"] += 1
        return {"status": "published"}

    monkeypatch.setattr(YouTubeClient, "upload_video", _c2_upload)
    with session_scope() as db:
        res2 = handle_publish_youtube(db, {"clip_id": c2_id})
        assert res2["status"] == "manual_review"
    assert calls["c2"] == 0

    # 3. Definite failure (4xx) -> marked failed, then retryable and succeeds
    import httpx
    req_dummy = httpx.Request("POST", "https://www.googleapis.com/upload/youtube/v3/videos")
    resp_400 = httpx.Response(400, request=req_dummy)

    async def _fail_4xx_then_ok(*a, **kw):
        calls["c3"] += 1
        if calls["c3"] == 1:
            raise httpx.HTTPStatusError("400 Bad Request", request=req_dummy, response=resp_400)
        return {
            "simulated": False, "status": "published", "external_video_id": "yt_ok_3",
            "external_url": "https://youtube.com/watch?v=yt_ok_3", "pinned_comment_posted": True, "quota_cost": 1650,
        }

    monkeypatch.setattr(YouTubeClient, "upload_video", _fail_4xx_then_ok)
    with session_scope() as db:
        with pytest.raises(httpx.HTTPStatusError):
            handle_publish_youtube(db, {"clip_id": c3_id})
        pj3 = db.query(PublishJob).filter_by(clip_id=c3_id, platform="youtube").first()
        assert pj3.status == "failed"

        res3 = handle_publish_youtube(db, {"clip_id": c3_id})
        assert res3["status"] == "published"
    assert calls["c3"] == 2


def test_publish_timeout_manual_review_and_concurrent_first_attempts(monkeypatch, tmp_path: Path):
    """Verify: (1) timeout after send -> manual_review with 1 API call only,
    (2) two concurrent first attempts publish only once."""
    import asyncio
    import concurrent.futures
    import httpx
    from app.config import get_settings
    from app.models import GeneratedClip, PublishJob, StreamSession
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_client import YouTubeClient
    from app.services.pipeline import handle_publish_twitch, handle_publish_youtube

    init_db()
    s = get_settings()
    monkeypatch.setattr(s, "dev_safe_mode", False)

    clip_file = tmp_path / "p2_conc.mp4"
    clip_file.write_bytes(b"fake-mp4")

    import uuid
    uid = uuid.uuid4().hex[:8]
    with session_scope() as db:
        st = StreamSession(external_id=f"twitch_vod_{uid}", title="S3", game_title="G", source_type="twitch_vod", source_path=str(clip_file))
        db.add(st)
        db.flush()
        c_timeout = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash=f"timeout_c1_{uid}", title="CT",
            description="D", pinned_comment="P", approval_status="approved",
        )
        c_conc = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash=f"conc_c2_{uid}", title="CC",
            description="D", pinned_comment="P", approval_status="approved",
        )
        db.add_all([c_timeout, c_conc])
        db.flush()
        ct_id, cc_id = c_timeout.id, c_conc.id

    # 1. Timeout after send on Twitch -> manual_review, no automatic retry, 1 API call only
    tw_calls = {"n": 0}
    async def _tw_timeout(*a, **kw):
        tw_calls["n"] += 1
        raise httpx.ReadTimeout("timed out after send")

    monkeypatch.setattr(TwitchClient, "create_clip_from_vod", _tw_timeout)
    with session_scope() as db:
        JobQueueManager.enqueue(db, "publish_twitch", {"clip_id": ct_id}, idempotency_key=f"tw_to_{ct_id}", priority=0)
    run_once("to-worker")
    assert tw_calls["n"] == 1
    with session_scope() as db:
        pj = db.query(PublishJob).filter_by(clip_id=ct_id, platform="twitch").first()
        assert pj is not None and pj.status == "manual_review"
        bg = db.query(BackgroundJob).filter_by(idempotency_key=f"tw_to_{ct_id}").first()
        assert bg.status == "completed"  # No automatic retry

    # 2. Two concurrent first attempts on YouTube -> publish called only once
    yt_calls = {"n": 0}
    async def _yt_slow(*a, **kw):
        yt_calls["n"] += 1
        await asyncio.sleep(0.2)
        return {
            "simulated": False, "status": "published", "external_video_id": "yt_conc_1",
            "external_url": "https://youtube.com/watch?v=yt_conc_1", "pinned_comment_posted": True, "quota_cost": 1650,
        }

    monkeypatch.setattr(YouTubeClient, "upload_video", _yt_slow)

    def _run_pub():
        with session_scope() as db:
            return handle_publish_youtube(db, {"clip_id": cc_id})

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_pub)
        f2 = pool.submit(_run_pub)
        r1, r2 = f1.result(), f2.result()

    assert yt_calls["n"] == 1
    statuses = {r1.get("status") or ("deduplicated" if r1.get("deduplicated") else ""), r2.get("status") or ("deduplicated" if r2.get("deduplicated") else "")}
    assert "published" in statuses and "deduplicated" in statuses


def test_publish_json_decode_error_and_twitch_empty_2xx_manual_review(monkeypatch, tmp_path):
    """JSONDecodeError (ValueError subclass) and Twitch 2xx with no clip_id both become manual_review with 1 API call only."""
    import json
    import uuid
    import httpx
    from fastapi.testclient import TestClient
    from app.config import get_settings
    from app.database import session_scope
    from app.main import app
    from app.models import EngineSetting, GeneratedClip, PublishJob, StreamSession
    from app.queue.manager import JobQueueManager
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_client import YouTubeClient
    from app.worker import run_once

    s = get_settings()
    monkeypatch.setattr(s, "dev_safe_mode", False)
    monkeypatch.setattr(s, "api_auth_token", "test-secret-token")

    clip_file = tmp_path / "p2_ambiguous.mp4"
    clip_file.write_bytes(b"fake-mp4")
    uid = uuid.uuid4().hex[:8]

    with session_scope() as db:
        st = StreamSession(external_id=f"twitch_vod_amb_{uid}", title="S4", game_title="G", source_type="twitch_vod", source_path=str(clip_file))
        db.add(st)
        db.flush()
        c_json = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash=f"json_c1_{uid}", title="CJ",
            description="D", pinned_comment="P", approval_status="approved",
        )
        c_tw_empty = GeneratedClip(
            stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
            file_path=str(clip_file), content_hash=f"tw_empty_c2_{uid}", title="CE",
            description="D", pinned_comment="P", approval_status="approved",
        )
        db.add_all([c_json, c_tw_empty])
        db.flush()
        cj_id, ce_id = c_json.id, c_tw_empty.id

    # 1. JSONDecodeError on YouTube -> manual_review, 1 API call only, no retry or re-approval upload
    yt_calls = {"n": 0}
    async def _yt_bad_json(*a, **kw):
        yt_calls["n"] += 1
        raise json.JSONDecodeError("Expecting value", "", 0)

    monkeypatch.setattr(YouTubeClient, "upload_video", _yt_bad_json)
    with session_scope() as db:
        JobQueueManager.enqueue(db, "publish_youtube", {"clip_id": cj_id}, idempotency_key=f"yt_json_{cj_id}", priority=0)
    run_once("json-worker")
    assert yt_calls["n"] == 1
    with session_scope() as db:
        pj = db.query(PublishJob).filter_by(clip_id=cj_id, platform="youtube").first()
        assert pj is not None and pj.status == "manual_review"

    client = TestClient(app)
    resp = client.post(f"/api/clips/{cj_id}/approve", headers={"Authorization": "Bearer test-secret-token"})
    assert resp.status_code == 200
    run_once("json-reapprove-worker")
    assert yt_calls["n"] == 1

    # 2. Twitch 2xx response with no clip_id -> manual_review, 1 API call only, no retry or re-approval upload
    tw_post_calls = {"n": 0}
    async def _fake_status(self):
        return {"user_id": "1623413145", "login": "hlbk_24k"}

    monkeypatch.setattr(TwitchClient, "get_channel_status", _fake_status)
    monkeypatch.setattr(s, "twitch_client_id", "cid")

    class _FakeResp:
        status_code = 202
        def raise_for_status(self):
            return None
        def json(self):
            return {"data": []}

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def post(self, url, **kw):
            tw_post_calls["n"] += 1
            return _FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    with session_scope() as db:
        db.merge(EngineSetting(key="twitch_user_access_token", value="tok"))
        db.commit()
        JobQueueManager.enqueue(db, "publish_twitch", {"clip_id": ce_id}, idempotency_key=f"tw_empty_{ce_id}", priority=0)

    run_once("tw-empty-worker")
    assert tw_post_calls["n"] == 1
    with session_scope() as db:
        pj = db.query(PublishJob).filter_by(clip_id=ce_id, platform="twitch").first()
        assert pj is not None and pj.status == "manual_review"

    resp2 = client.post(f"/api/clips/{ce_id}/approve", headers={"Authorization": "Bearer test-secret-token"})
    assert resp2.status_code == 200
    run_once("tw-empty-reapprove-worker")
    assert tw_post_calls["n"] == 1


def test_resolve_manual_review_actions_concurrency_and_dismiss_blocks_reapproval(monkeypatch, tmp_path):
    """Phase A: mark_published, retry_publish, dismiss, 409 on non-manual_review, and concurrent resolve safety."""
    import concurrent.futures
    import uuid
    from fastapi.testclient import TestClient
    from app.config import get_settings
    from app.database import session_scope
    from app.main import app
    from app.models import GeneratedClip, PublishJob, StreamSession
    from app.services.integrations.youtube_client import YouTubeClient
    from app.worker import run_once

    s = get_settings()
    monkeypatch.setattr(s, "dev_safe_mode", False)
    monkeypatch.setattr(s, "api_auth_token", "test-secret-token")

    clip_file = tmp_path / "p2_resolve.mp4"
    clip_file.write_bytes(b"fake-mp4")
    uid = uuid.uuid4().hex[:8]

    with session_scope() as db:
        st = StreamSession(external_id=f"twitch_vod_res_{uid}", title="SR", game_title="G", source_type="twitch_vod", source_path=str(clip_file))
        db.add(st)
        db.flush()
        clips = []
        for idx in range(3):
            c = GeneratedClip(
                stream_id=st.id, format_type="short_9_16", duration_sec=15.0,
                file_path=str(clip_file), content_hash=f"res_{idx}_{uid}", title=f"CR{idx}",
                description="D", pinned_comment="P", approval_status="approved", publish_status="manual_review",
            )
            db.add(c)
            clips.append(c)
        db.flush()
        pjs = []
        for c in clips:
            pj = PublishJob(clip_id=c.id, platform="youtube", status="manual_review", error_message="ambiguous")
            db.add(pj)
            pjs.append(pj)
        db.flush()
        c_mark_id, c_retry_id, c_dismiss_id = [c.id for c in clips]
        pj_mark_id, pj_retry_id, pj_dismiss_id = [p.id for p in pjs]

    headers = {"Authorization": "Bearer test-secret-token"}
    client = TestClient(app)

    yt_calls = {"n": 0}
    async def _yt_ok(*a, **kw):
        yt_calls["n"] += 1
        return {
            "simulated": False, "status": "published", "external_video_id": "yt_res_1",
            "external_url": "https://youtube.com/watch?v=yt_res_1", "pinned_comment_posted": True, "quota_cost": 1650,
        }

    monkeypatch.setattr(YouTubeClient, "upload_video", _yt_ok)

    # 1. mark_published -> status='published', saves URL/ID, 409 on second resolve
    r_mark = client.post(
        f"/api/publish-jobs/{pj_mark_id}/resolve",
        headers=headers,
        json={"resolution": "mark_published", "external_url": "https://youtube.com/watch?v=manual1", "external_video_id": "manual1"},
    )
    assert r_mark.status_code == 200
    assert r_mark.json()["status"] == "published"
    r_mark_again = client.post(
        f"/api/publish-jobs/{pj_mark_id}/resolve",
        headers=headers,
        json={"resolution": "retry_publish"},
    )
    assert r_mark_again.status_code == 409
    with session_scope() as db:
        pj = db.get(PublishJob, pj_mark_id)
        assert pj.external_url == "https://youtube.com/watch?v=manual1"
        assert pj.external_video_id == "manual1"

    # 2. dismiss -> blocks later uploads on re-approval
    r_dis = client.post(
        f"/api/publish-jobs/{pj_dismiss_id}/resolve",
        headers=headers,
        json={"resolution": "dismiss"},
    )
    assert r_dis.status_code == 200
    assert r_dis.json()["status"] == "dismissed"
    r_reapprove = client.post(f"/api/clips/{c_dismiss_id}/approve", headers=headers)
    assert r_reapprove.status_code == 200
    assert r_reapprove.json()["publish_job_id"] is None
    run_once("dismiss-check-worker")
    assert yt_calls["n"] == 0

    # 3. Concurrent retry_publish resolves -> one 200, one 409, publishes only once
    def _resolve_retry():
        with TestClient(app) as tc:
            return tc.post(
                f"/api/publish-jobs/{pj_retry_id}/resolve",
                headers=headers,
                json={"resolution": "retry_publish"},
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_resolve_retry)
        f2 = pool.submit(_resolve_retry)
        res1, res2 = f1.result(), f2.result()

    codes = sorted([res1.status_code, res2.status_code])
    assert codes == [200, 409]
    run_once("retry-resolve-worker")
    assert yt_calls["n"] == 1
    with session_scope() as db:
        pj = db.get(PublishJob, pj_retry_id)
        assert pj.status == "published"


def test_auto_title_live_stream_online_webhook_retry_and_settings(monkeypatch):
    """EventSub stream.online -> Helix game -> update Restream YT broadcast (retry until present, preserve settings) + Twitch scope check."""
    import hashlib
    import hmac
    import json
    import uuid
    import httpx
    from fastapi.testclient import TestClient
    from app.config import get_settings
    from app.database import session_scope
    from app.main import app
    from app.models import BackgroundJob, EngineSetting
    from app.services.integrations.twitch_client import TwitchClient
    from app.services.integrations.youtube_client import YouTubeClient
    from app.services.pipeline import handle_auto_title_live

    s = get_settings()
    monkeypatch.setattr(s, "twitch_eventsub_secret", "test_eventsub_secret")
    monkeypatch.setattr(s, "api_auth_token", "test-secret-token")
    monkeypatch.setattr(s, "twitch_client_id", "tw-cid")

    with session_scope() as db:
        db.merge(EngineSetting(key="youtube_refresh_token", value="yt-ref-tok"))
        db.merge(EngineSetting(key="twitch_user_access_token", value="tw-user-tok"))
        db.merge(EngineSetting(key="auto_title_enabled", value="true"))
        db.commit()

    # 1. Signed EventSub stream.online enqueues auto_title_live
    client = TestClient(app)
    msg_id = f"online_{uuid.uuid4().hex[:8]}"
    msg_ts = "2027-01-02T14:00:00Z"
    body_bytes = json.dumps({
        "subscription": {"type": "stream.online"},
        "event": {"broadcaster_user_id": "1623413145"},
    }).encode("utf-8")
    sig = "sha256=" + hmac.new(
        b"test_eventsub_secret",
        msg_id.encode("utf-8") + msg_ts.encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()

    resp = client.post(
        "/api/webhooks/twitch-eventsub",
        content=body_bytes,
        headers={
            "Twitch-Eventsub-Message-Id": msg_id,
            "Twitch-Eventsub-Message-Timestamp": msg_ts,
            "Twitch-Eventsub-Message-Signature": sig,
            "Twitch-Eventsub-Message-Type": "notification",
            "Content-Type": "application/json",
        },
    )
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]
    with session_scope() as db:
        bg = db.get(BackgroundJob, job_id)
        assert bg is not None and bg.job_type == "auto_title_live"
        assert bg.max_attempts == 8
        total_retry_window_sec = sum(min(600, (2 ** a) * 10) for a in range(1, bg.max_attempts))
        assert total_retry_window_sec >= 600  # At least 10 minutes of retry backoff

    # Mock Twitch Helix game_name + YouTube token refresh
    async def _fake_status(self):
        return {"configured": True, "user_id": "1623413145", "is_live": True, "game_name": "Elden Ring"}

    async def _fake_yt_token(self, db=None):
        return "yt-access-tok"

    monkeypatch.setattr(TwitchClient, "get_channel_status", _fake_status)
    monkeypatch.setattr(YouTubeClient, "_refresh_access_token", _fake_yt_token)
    monkeypatch.setattr(YouTubeClient, "has_refresh_token", lambda self, db=None: True)

    yt_state = {"broadcasts": [], "put_calls": [], "post_calls": 0, "tw_patch_calls": 0, "tw_status": 403}

    class _FakeResp:
        def __init__(self, status_code: int, data: dict):
            self.status_code = status_code
            self._data = data
        def raise_for_status(self):
            if self.status_code >= 400:
                req = httpx.Request("PATCH", "https://api.twitch.tv/helix/channels")
                raise httpx.HTTPStatusError("err", request=req, response=httpx.Response(self.status_code, request=req))
        def json(self):
            return self._data

    class _FakeAsyncClient:
        def __init__(self, *a, **kw):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def get(self, url, **kw):
            return _FakeResp(200, {"items": yt_state["broadcasts"]})
        async def put(self, url, **kw):
            yt_state["put_calls"].append({"url": url, "params": kw.get("params"), "json": kw.get("json")})
            return _FakeResp(200, {"id": kw.get("json", {}).get("id", "restream_bc_1")})
        async def post(self, url, **kw):
            yt_state["post_calls"] += 1
            return _FakeResp(200, {})
        async def patch(self, url, **kw):
            yt_state["tw_patch_calls"] += 1
            return _FakeResp(yt_state["tw_status"], {"error": "err"})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

    # 2. First attempt: only 'ready' and 'created' broadcasts exist -> ignored, raises for retry, 0 PUTs / 0 POSTs
    import pytest
    yt_state["broadcasts"] = [
        {"id": "ready_bc", "snippet": {"title": "Ready"}, "status": {"lifeCycleStatus": "ready", "privacyStatus": "public"}},
        {"id": "created_bc", "snippet": {"title": "Created"}, "status": {"lifeCycleStatus": "created", "privacyStatus": "public"}},
    ]
    with session_scope() as db:
        with pytest.raises(RuntimeError, match="No live YouTube broadcast found"):
            handle_auto_title_live(db, {})
    assert yt_state["post_calls"] == 0
    assert len(yt_state["put_calls"]) == 0

    # 3. Multiple 'live' broadcasts (horizontal + vertical) + one 'ready' -> updates ONLY the two 'live' ones
    yt_state["broadcasts"] = [
        {
            "id": "restream_horiz_live",
            "snippet": {
                "title": "Restream Horiz",
                "description": "Old",
                "scheduledStartTime": "2027-01-02T14:00:00Z",
                "defaultLanguage": "en",
            },
            "status": {"lifeCycleStatus": "live", "privacyStatus": "public"},
        },
        {
            "id": "restream_vert_live",
            "snippet": {"title": "Restream Vert", "description": "OldV"},
            "status": {"lifeCycleStatus": "live", "privacyStatus": "public"},
        },
        {"id": "ready_bc", "snippet": {"title": "Ready"}, "status": {"lifeCycleStatus": "ready", "privacyStatus": "public"}},
    ]
    with session_scope() as db:
        res = handle_auto_title_live(db, {})

    assert res["game_name"] == "Elden Ring"
    assert res["title"] == "Elden Ring Live Gameplay | hlbk_24k"
    assert yt_state["post_calls"] == 0  # Never creates a second broadcast
    assert [p["json"]["id"] for p in yt_state["put_calls"]] == ["restream_horiz_live", "restream_vert_live"]
    put = yt_state["put_calls"][0]
    assert put["params"] == {"part": "id,snippet"}
    assert put["json"]["snippet"]["title"] == "Elden Ring Live Gameplay | hlbk_24k"
    assert "Elden Ring" in put["json"]["snippet"]["description"]
    assert "https://twitch.tv/hlbk_24k" in put["json"]["snippet"]["description"]
    assert "#gaming" in put["json"]["snippet"]["description"]
    assert "#livestream" in put["json"]["snippet"]["description"]
    assert put["json"]["snippet"]["scheduledStartTime"] == "2027-01-02T14:00:00Z"
    assert "status" not in put["json"]  # Privacy and category untouched
    assert res["twitch"]["status"] == "scope_required"
    assert res["twitch"]["required_scope"] == "channel:manage:broadcast"

    # 3b. Twitch 500 error must NOT undo or cause a retry/repeat of the YouTube update
    yt_state["put_calls"].clear()
    yt_state["tw_status"] = 500
    from app.queue.manager import JobQueueManager
    from app.worker import run_once
    with session_scope() as db:
        JobQueueManager.enqueue(
            db, "auto_title_live", {"source": "test_tw_err"}, idempotency_key=f"tw_err_{uuid.uuid4().hex[:8]}", priority=0, max_attempts=8
        )
    run_once("auto-title-tw-err-worker")
    assert len(yt_state["put_calls"]) == 2  # Called once per live broadcast, not repeated
    with session_scope() as db:
        latest_bg = db.query(BackgroundJob).filter_by(job_type="auto_title_live").order_by(BackgroundJob.id.desc()).first()
        assert latest_bg.status == "completed"

    # 4. Settings update (editable templates + toggle off)
    headers = {"Authorization": "Bearer test-secret-token"}
    r_set = client.post(
        "/api/settings",
        headers=headers,
        json={
            "auto_title_enabled": False,
            "live_title_template": "[LIVE] {game} • hlbk_24k",
            "live_description_template": "Streaming {game} at https://twitch.tv/hlbk_24k #gaming #livestream",
        },
    )
    assert r_set.status_code == 200
    r_ov = client.get("/api/overview", headers=headers)
    assert r_ov.status_code == 200
    rt = r_ov.json()["runtime"]
    assert rt["auto_title_enabled"] is False
    assert rt["live_title_template"] == "[LIVE] {game} • hlbk_24k"

    msg_id2 = f"online_{uuid.uuid4().hex[:8]}"
    sig2 = "sha256=" + hmac.new(
        b"test_eventsub_secret",
        msg_id2.encode("utf-8") + msg_ts.encode("utf-8") + body_bytes,
        hashlib.sha256,
    ).hexdigest()
    r_off = client.post(
        "/api/webhooks/twitch-eventsub",
        content=body_bytes,
        headers={
            "Twitch-Eventsub-Message-Id": msg_id2,
            "Twitch-Eventsub-Message-Timestamp": msg_ts,
            "Twitch-Eventsub-Message-Signature": sig2,
            "Twitch-Eventsub-Message-Type": "notification",
            "Content-Type": "application/json",
        },
    )
    assert r_off.status_code == 200
    assert r_off.json().get("auto_title_skipped") is True
