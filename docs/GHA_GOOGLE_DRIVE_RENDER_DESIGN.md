# GitHub Actions Rendering + Google Drive Storage Design

Status: **DESIGN ONLY — awaiting approval before implementation**  
Branch: `docs/gha-gdrive-render-design`  
Scope: Offload memory-heavy FFmpeg Short/Compilation rendering from Render Free (512 MB RAM) to GitHub Actions (`ubuntu-latest`, 7 GB RAM) using private Google Drive storage (`drive.file` scope), plus a dashboard workflow to resolve `manual_review` publish jobs.

---

## 1. Architecture Overview

Render Free (512 MB RAM) runs the FastAPI control plane, Supabase Postgres queue, OAuth token management, lightweight jobs (`sync_twitch_vods`, `publish_youtube`, `publish_twitch`, `cleanup_storage`), and short-lived media proxy streaming.  
GitHub Actions (`ubuntu-latest`, 7 GB RAM, 14 GB SSD) runs the CPU/RAM-heavy jobs (`analyze_stream`, `render_short`, `render_compilation`) on a schedule (`cron`) and `workflow_dispatch`.

```text
Render (API + Postgres + Lightweight Worker, 512 MB)
  ├── Stores OAuth refresh token in EngineSetting (never sent to GHA)
  ├── Issues short-lived 1h Google access_token on /api/worker/gha-claim
  └── Streams private Drive files to Dashboard via /api/media/proxy/{clip_id}

GitHub Actions (ubuntu-latest, 7 GB RAM)
  ├── Triggers on schedule / workflow_dispatch (NEVER pull_request)
  ├── Calls POST /api/worker/gha-claim (Bearer API_AUTH_TOKEN)
  ├── Downloads source VOD from Drive (chunked stream to disk)
  ├── Runs highlight analysis / FFmpeg Short & Compilation render
  ├── Uploads output MP4 + JPG to private Drive folder (resumable 8 MB chunks)
  └── Calls POST /api/worker/gha-complete (verifies lease, saves Drive file IDs)
```

---

## 2. Google Drive Storage (`drive.file` Scope & Privacy)

- **Scope:** Add `https://www.googleapis.com/auth/drive.file` to `YouTubeClient.SCOPES` in `backend/app/services/integrations/youtube_client.py`.
  - `drive.file` is least-privilege: the app can **only** access files and folders it created itself. Existing Gmail attachments, Google Photos, and unrelated Drive files remain inaccessible.
- **App-Created Folder Hierarchy:**
  - On first Drive operation, create a root folder `hlbk-creator-engine` (`mimeType: application/vnd.google-apps.folder`) and subfolders `streams`, `clips`, and `thumbnails`.
  - Persist their folder IDs in `EngineSetting` (`gdrive_root_folder_id`, `gdrive_streams_folder_id`, `gdrive_clips_folder_id`, `gdrive_thumbnails_folder_id`) to prevent duplicate folders.
- **Private by Default:**
  - Never call `/drive/v3/files/{fileId}/permissions` with `type: "anyone"`.
  - Store references as `gdrive://<file_id>` in `StreamSession.source_path`, `GeneratedClip.file_path`, and `GeneratedClip.thumbnail_path`.

---

## 3. Resumable Chunked Upload & Download (Low RAM)

Neither Render nor GHA loads whole video files into memory:

- **Resumable Chunked Upload:**
  1. Initiate session: `POST https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable` with JSON metadata (`name`, `parents: [folder_id]`, `mimeType`) and `X-Upload-Content-Length`.
  2. Stream file from disk in **8 MB** (multiple of 256 KB as required by Drive API) chunks using `PUT <session_uri>` with `Content-Range: bytes <start>-<end>/<total>`.
  3. On `308 Resume Incomplete` or transient `5xx`/network drop, query upload status (`Content-Range: bytes */<total>`) and resume from the last committed byte.
- **Chunked Streaming Download:**
  - `GET https://www.googleapis.com/drive/v3/files/{fileId}?alt=media` using `httpx.AsyncClient.stream("GET", ...)` writing `256 KB` chunks directly to disk.
  - Supports HTTP `Range` headers for resumable downloads on large VODs.

---

## 4. OAuth Re-Consent, Publishing Status & Public Repo Security

### A. OAuth Re-Consent
- `YouTubeClient.get_authorize_url()` already sets `access_type="offline"`, `prompt="consent"`, and `include_granted_scopes="true"`.
- Adding `drive.file` to `SCOPES` means a single one-time re-authorization via `/api/auth/youtube/login` grants both YouTube publishing and private Drive storage under one refresh token stored in `EngineSetting`.

### B. Google OAuth Consent Screen: Testing vs. Production (7-Day Token Expiry)
- **Critical limitation:** While a Google Cloud OAuth app is in **Testing** publishing status, Google **expires refresh tokens after 7 days**, which will break unattended GHA/Render jobs weekly.
- **Mitigation:** Publish the OAuth app to **Production** in Google Cloud Console (*APIs & Services → OAuth consent screen → Publish App*). For a single-creator app, you do not need third-party verification to avoid the 7-day expiry—you simply accept the "Unverified app" warning once during your own consent flow (up to 100-user cap). Keep an alert in `/api/setup/status` if token refresh returns `invalid_grant` so re-consent is immediately visible in the dashboard.

### C. Safe Secrets in a Public Repository (`shahid-24k/hlbk-creator-engine`)
- **Workflow triggers:** Allow **only** `schedule` and `workflow_dispatch` on `main`. Never use `pull_request` or `pull_request_target` on render workflows.
- **Never pass secrets in `workflow_dispatch` inputs:** Dispatch inputs are logged in plaintext in public Actions UI.
- **Minimal GitHub Secrets:** Store only `HLBK_API_URL` and `API_AUTH_TOKEN` in GitHub Repository Secrets. Do **not** store `YOUTUBE_CLIENT_SECRET` or `youtube_refresh_token` in GitHub.
- **Short-lived token vending via Render:**
  - GHA calls `POST /api/worker/gha-claim` (authenticated with `API_AUTH_TOKEN`).
  - Render claims the next `analyze_stream` / `render_short` / `render_compilation` job (`FOR UPDATE SKIP LOCKED`), refreshes a **1-hour `access_token`** from its stored refresh token, and returns `{ job_id, worker_id, gdrive_access_token, ... }` over HTTPS.
  - The GHA step immediately masks `echo "::add-mask::$GDRIVE_ACCESS_TOKEN"`.
  - If a render runs longer than 50 minutes, GHA calls `POST /api/worker/gha-renew` (verifying `owns_lease`) to extend the job lease and obtain a fresh 1-hour `access_token`.
  - On completion, GHA calls `POST /api/worker/gha-complete` with `{ job_id, worker_id, ... }`; Render verifies `owns_lease` before committing `GeneratedClip` / `Highlight` rows.

---

## 5. Dashboard Preview Without Public Links & Load on Render

- **Authenticated Proxy Route:**
  - Keep Drive files private. Add `GET /api/media/proxy/{clip_id}?kind=video|thumb&exp=...&sig=...`.
  - Frontend requests a short-lived (e.g., 5-minute) signed URL from `GET /api/clips/{clip_id}/preview-url` (authenticated by `Authorization: Bearer <API_AUTH_TOKEN>`), then sets `<video src>` / `<img src>` to that signed proxy URL.
  - This allows native HTML5 `<video>` seeking (`Range` requests) without putting `API_AUTH_TOKEN` in query strings or making Drive links public.
- **Load on Render (512 MB RAM):**
  - Render caches the refreshed Google `access_token` in memory (until 5 min before expiry) so scrubbing a video does not trigger repeated OAuth calls.
  - The proxy forwards the browser's `Range` header to Drive (`files/{id}?alt=media`) and streams `256 KB` chunks via FastAPI `StreamingResponse` (`206 Partial Content`), keeping Render RAM overhead to ~10–20 MB per active preview.
  - Bandwidth impact is minimal for single-creator dashboard review (only previewed clips are streamed).

---

## 6. Cleanup & 15 GB Google Drive Quota Handling

Free Google accounts share **15 GB** across Gmail, Google Photos, and Google Drive.

- **Pre-Upload Quota Check:**
  - Before uploading a VOD or rendered output, query `GET https://www.googleapis.com/drive/v3/about?fields=storageQuota` (`limit`, `usage`, `usageInDrive`).
  - Enforce configurable safety guardrails: `GDRIVE_MAX_USAGE_PCT=85` and `GDRIVE_MIN_FREE_MB=2048` (reserves at least 2 GB for Gmail).
  - If below threshold, trigger `cleanup_storage` first; if still insufficient, fail the ingest/upload with a clear `quota_warning` event in the dashboard rather than filling Gmail.
- **Automated Retention (`cleanup_storage`):**
  - **Source VODs (`streams/`):** Highest storage consumer (1–4 GB each). Delete from Drive (`DELETE /drive/v3/files/{fileId}`) automatically once all `render_short` and `render_compilation` jobs for that `StreamSession` are `completed` (or after `GDRIVE_VOD_RETENTION_HOURS=48`).
  - **Published Clips (`clips/`):** Delete from Drive after `GDRIVE_CLIP_RETENTION_DAYS=7` once all enabled `PublishJob`s are `published` (or `dismissed`), preserving the `GeneratedClip` metadata and YouTube/Twitch URLs in Postgres.

---

## 7. Dashboard Action to Resolve `manual_review` Items

Currently, `PublishJob.status = "manual_review"` blocks automatic retries and re-approvals to prevent duplicate uploads, but the dashboard only displays a `MANUAL REVIEW` badge with no resolution controls.

### Backend Endpoint
Add `POST /api/publish-jobs/{publish_job_id}/resolve` (`dependencies=[Depends(require_api_auth)]`) accepting:
```json
{
  "resolution": "mark_published" | "retry_publish" | "dismiss",
  "external_url": "https://...",
  "external_video_id": "..."
}
```
- **`mark_published`:** User verified the clip *did* publish on YouTube/Twitch. Sets `PublishJob.status = "published"`, saves `external_url` / `external_video_id`, updates `clip.publish_status = "published"`, and prevents any future upload.
- **`retry_publish`:** User verified the clip *did not* publish on the platform. Transitions `PublishJob.status` from `"manual_review"` → `"failed"`, resets `clip.publish_status = "queued"`, and enqueues `publish_youtube` or `publish_twitch` (only if `clip.approval_status == "approved"`).
- **`dismiss`:** Marks `PublishJob.status = "dismissed"` and `clip.publish_status = "dismissed"` so it is cleared from active alerts without uploading.

### Frontend UI (`frontend/src/App.tsx`)
In the Clips & Publish Queue cards, whenever a `PublishJob` is in `manual_review`:
- Show a clear warning banner: *"Uncertain upload outcome — check YouTube/Twitch before retrying."*
- Render three actions:
  1. **Confirm Published** (with optional URL input) → calls `mark_published`.
  2. **Not Published — Retry** (with confirmation prompt) → calls `retry_publish`.
  3. **Dismiss** → calls `dismiss`.

---

## 8. Free-Tier Limits & Tradeoffs

| Resource | Limit | Impact & Mitigation |
| :--- | :--- | :--- |
| **GitHub Actions (Public Repo)** | Unlimited free minutes on standard `ubuntu-latest` runners (20 concurrent jobs max) | Zero runner-minute cost; keep `workflow_dispatch` + `schedule` (`*/15 * * * *` or event-triggered via Render `workflow_dispatch` when a VOD finishes). |
| **Google Drive Free Tier** | 15 GB shared with Gmail/Photos | Automated VOD deletion post-render + 2 GB safety reserve prevents Gmail disruption. |
| **Render Free Web Service** | 512 MB RAM, sleeps after 15 min idle | API wakes on GHA/cron/dashboard hit; no FFmpeg rendering runs on Render. |
| **Google OAuth App (Testing)** | Refresh tokens expire every 7 days | Must switch OAuth consent screen to **Production** to avoid weekly re-login. |
