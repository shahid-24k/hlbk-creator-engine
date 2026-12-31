# HLBK CREATOR ENGINE
### Stream. Detect. Create. Publish.
### Twitch: `hlbk_24k` (https://twitch.tv/hlbk_24k)

**HLBK Creator Engine** is a production-ready, game-agnostic autonomous gaming content platform. It connects OBS multistreaming (Twitch + YouTube), universal no-mic highlight detection (Visual + Audio + OCR), automated 9:16 YouTube Shorts & 16:9 compilation rendering, Twitch/YouTube API publishing, a persistent crash-recoverable cloud worker queue, and a modern dark-themed React dashboard.

---

## Architecture Overview

1. **Control Plane (`backend/app/main.py`)**: FastAPI REST API + static media server (`/api/*`, `/media/*`).
2. **Persistent Job Queue (`backend/app/queue/manager.py`)**: SQLAlchemy-backed queue (SQLite WAL locally, PostgreSQL in cloud) with idempotency keys, worker leases, automatic stale-job recovery after crashes, exponential backoff retries, and dead-letter handling.
3. **Cloud-First Background Worker (`backend/app/worker.py`)**: Runs independently of your laptop (`python -m app.worker` or Docker `worker` service) to analyze streams, render Shorts, publish to YouTube, and clean temporary files.
4. **Universal AI Highlight Engine (`backend/app/services/highlight_engine/`)**:
   - **Visual**: OpenCV motion energy, luminance/color flashes, and scene-cut detection.
   - **Audio**: FFmpeg PCM extraction + NumPy RMS & transient peak detection (zero microphone dependency).
   - **OCR**: Pluggable HUD scanner (`pytesseract` + OpenCV HUD-change detector) for score jumps and victory/kill banners.
   - **Context Fusion**: Combines signals with pre-roll and post-roll context windows.
5. **Shorts & Compilation Renderer (`backend/app/services/clip_generator/`)**:
   - Motion-tracked 9:16 vertical cropping (`1080x1920`)
   - Clean HLBK watermark + mandatory **`LIVE ON TWITCH: hlbk_24k`** overlay
   - Automated YouTube title, description (`https://twitch.tv/hlbk_24k`), hashtags, and pinned comment
   - Optional 16:9 highlight compilations
6. **Dashboard (`frontend/`)**: React + TypeScript + Tailwind CSS dark-mode SaaS UI.

---

## Quick Start (Local Development)

### 1. Configure Environment
```bash
cp .env.example .env
```
Keep `DEV_SAFE_MODE=true` and `PUBLISHING_MODE=approval` while testing so nothing is uploaded to real channels.

### 2. Start Backend API & Background Worker
```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 0.0.0.0 --port 8000
```
In a second terminal, start the autonomous worker:
```powershell
.\.venv\Scripts\python.exe backend\app\worker.py
```

### 3. Start Dashboard
```powershell
cd frontend
npm run dev
```
Open `http://localhost:5173`.

---

## Cloud Deployment (Runs After Laptop Shutdown)

1. Copy `.env.example` to `.env` and fill in `POSTGRES_PASSWORD`, Twitch/YouTube OAuth credentials, and set `DEV_SAFE_MODE=false` when ready for production.
2. Launch the full stack on any cloud VM (AWS EC2, GCP Compute Engine, Hetzner, DigitalOcean, Oracle Free Tier):
```bash
cd deploy
docker compose up -d --build
```
3. Point OBS Studio to your cloud RTMP ingest (`rtmp://<YOUR_CLOUD_IP>:1935/live/hlbk_stream`) so your laptop uploads **one** stream while the cloud relays simultaneously to Twitch (`hlbk_24k`) and YouTube Live.

---

## Running Automated Tests
```powershell
.\.venv\Scripts\python.exe -m pytest -v
```
