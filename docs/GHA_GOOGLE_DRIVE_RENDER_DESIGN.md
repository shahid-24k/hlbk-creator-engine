# GitHub Actions Rendering + Google Drive Storage Design

Status: **DESIGN ONLY — awaiting approval before implementation**  
Branch: `docs/gha-gdrive-render-design`  
Scope: Offload Twitch VOD download and memory-heavy FFmpeg Short/Compilation rendering from Render Free (512 MB RAM) to GitHub Actions (`ubuntu-latest`), store rendered/manual media in private Google Drive (`drive.file` scope via a separate OAuth grant), document YouTube API audit constraints, and add a dashboard action to resolve `manual_review` publish jobs.

---

## 1. Architecture Overview

Render Free (512 MB RAM) runs **only** the FastAPI control plane, Supabase Postgres queue, OAuth token management, lightweight metadata/publishing jobs (`sync_twitch_vods` metadata-only, `publish_youtube`, `publish_twitch`, `cleanup_storage`), and short-lived media proxy streaming.  
**Render never downloads Twitch VODs with `yt-dlp` and never uploads Twitch VODs to Google Drive.**

GitHub Actions (`ubuntu-latest` on a **public repository**) runs VOD download + CPU/RAM-heavy jobs (`analyze_stream`, `render_short`, `render_compilation`) on `schedule` and `workflow_dispatch`.

```text
Render (API + Postgres + Lightweight Worker, 512 MB RAM)
  ├── sync_twitch_vods: polls Twitch Helix metadata ONLY -> saves vod_url in StreamSession
  ├── Stores separate youtube_refresh_token & gdrive_refresh_token in EngineSetting
  ├── Issues short-lived 1h Drive-only access_token on POST /api/worker/gha-claim
  ├── Streams private Drive clips to Dashboard via /api/media/proxy/{clip_id}
  └── Runs publish_youtube / publish_twitch / cleanup_storage

GitHub Actions (public repo ubuntu-latest: 4 vCPU, 16 GB RAM, 14 GB SSD)
  ├── Triggers on schedule / workflow_dispatch (NEVER pull_request)
  ├── Calls POST /api/worker/gha-claim (Bearer API_AUTH_TOKEN)
  ├── Downloads Twitch VOD directly via yt-dlp to runner SSD (or Drive if manual upload)
  ├── Runs highlight analysis + FFmpeg Short & Compilation render on local SSD
  ├── Uploads ONLY rendered clips (.mp4) + thumbnails (.jpg) to private Drive (8 MB chunks)
  └── Calls POST /api/worker/gha-complete (verifies lease, saves gdrive:// file IDs)
```

### Where Manual Uploads Go
Because Render Free has 512 MB RAM and an ephemeral filesystem, manual video uploads (`POST /api/streams/upload`) must **not** be buffered on Render's disk or RAM:
- **Path:** Render streams incoming multipart upload chunks (`256 KB`) directly into a Google Drive **resumable upload session** inside the private `hlbk-creator-engine/streams/` folder, storing `gdrive://<file_id>` in `StreamSession.source_path` (with `source_type="manual_upload"`).
- **Lifecycle:** When GHA claims `analyze_stream` / `render_short` for a `manual_upload`, it downloads the file from Drive (`gdrive://<file_id>`) using its Drive-only token; for `twitch_vod`, GHA downloads directly from Twitch via `yt-dlp`. Once all renders for a `manual_upload` complete, `cleanup_storage` deletes the source file from Drive `streams/`.

---

## 2. Google Drive Storage (`drive.file` Scope & Separate OAuth Grant)

### Separate OAuth Grant (Drive-Only Runner Token)
- **Verification against Google OAuth 2.0 docs:** Google's official OAuth 2.0 Web Server documentation (`https://developers.google.com/identity/protocols/oauth2/web-server#offline`) for `POST https://oauth2.googleapis.com/token` with `grant_type=refresh_token` documents **only** `client_id`, `client_secret`, `refresh_token`, and `grant_type`. Google does **not** document refresh-time downscoping via a `scope` parameter.
- **Design decision:** Use a **separate OAuth grant** for Google Drive (`gdrive_refresh_token` in `EngineSetting`, separate from `youtube_refresh_token`), authorized via `/api/auth/gdrive/login` and `/api/auth/gdrive/callback` with **only** `https://www.googleapis.com/auth/drive.file`.
- The Drive OAuth flow must **not** set `include_granted_scopes`, and Phase B must verify the returned `scope` is `drive.file` only.
- Consequently, when Render refreshes `gdrive_refresh_token` for `/api/worker/gha-claim`, the resulting 1-hour `access_token` sent to GHA is **strictly Drive-only** (`drive.file`) and has **zero** YouTube upload or comment permissions.

### App-Created Folder & Privacy
- `drive.file` grants access **only** to files and folders created by this app (`HLBK Creator Engine`); existing Gmail, Google Photos, and unrelated Drive files are inaccessible.
- On first Drive operation, create `hlbk-creator-engine` (`streams/`, `clips/`, `thumbnails/`) and persist folder IDs in `EngineSetting` (`gdrive_root_folder_id`, etc.).
- Never call `/drive/v3/files/{fileId}/permissions` with `type: "anyone"`. All files stay private to the owner's Google account.

---

## 3. Resumable Chunked Upload & Download (Low RAM)

- **Upload (GHA outputs & Render manual-upload stream-through):**
  1. `POST https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable` with JSON metadata (`name`, `parents: [folder_id]`, `mimeType`) and `X-Upload-Content-Length`.
  2. Stream **8 MB** chunks (a multiple of Drive's 256 KB requirement) via `PUT <session_uri>` with `Content-Range: bytes <start>-<end>/<total>`.
  3. On `308 Resume Incomplete` or transient `5xx`/disconnect, query `Content-Range: bytes */<total>` and resume from the last committed byte.
- **Download:**
  - `GET https://www.googleapis.com/drive/v3/files/{fileId}?alt=media` via `httpx.AsyncClient.stream("GET", ...)` writing `256 KB` chunks directly to disk, supporting `Range` headers for resume.

---

## 4. OAuth Publishing Status & Public Repo Security

### Google OAuth Consent Screen: Testing vs. Production (7-Day Expiry)
- If the Google Cloud OAuth consent screen is in **Testing** mode, Google **expires refresh tokens after 7 days**, breaking unattended GHA and Render jobs weekly.
- **Action:** Switch the OAuth consent screen to **Production** (*APIs & Services → OAuth consent screen → Publish App*). For a single-creator app (under the 100-user unverified cap), you accept the "Unverified app" screen once during your own consent flow and refresh tokens no longer expire every 7 days. Surface `invalid_grant` clearly in `/api/setup/status` if re-consent is ever needed.

### Safe Secrets in a Public Repository (`shahid-24k/hlbk-creator-engine`)
- **Triggers:** Allow **only** `schedule` and `workflow_dispatch` on `main`. Never trigger on `pull_request` or `pull_request_target`.
- **Dispatch inputs:** Never pass tokens or URLs in `workflow_dispatch` `inputs` (visible in public Actions logs).
- **Minimal GitHub Secrets:** Store only `HLBK_API_URL` and `API_AUTH_TOKEN` in GitHub Repository Secrets. Never store `YOUTUBE_CLIENT_SECRET`, `youtube_refresh_token`, or `gdrive_refresh_token` in GitHub.
- **Short-lived token vending:** `POST /api/worker/gha-claim` returns a 1-hour Drive-only `access_token`; GHA masks it with `::add-mask::$GDRIVE_ACCESS_TOKEN`. Long runs (>50 min) call `POST /api/worker/gha-renew` (checking `owns_lease`) to renew the lease and get a fresh 1-hour Drive-only token.

---

## 5. YouTube API Audit Status & Public Uploads

- **Official Policy:** Per Google's official YouTube Data API v3 documentation ([`videos.insert`](https://developers.google.com/youtube/v3/docs/videos/insert) and [Revision History](https://developers.google.com/youtube/v3/revision_history)), API projects created on or after **July 28, 2020** that have **not** completed a **YouTube API Services Compliance Audit** have all videos uploaded via `videos.insert` restricted/locked to **`private`** viewing mode (even if `status.privacyStatus="public"` is requested).
- **Quota:** Default project quota is **10,000 units/day** (`videos.insert` = 1,600 units, `commentThreads.insert` = 50 units → max ~6 Shorts/day).
- **Operational Impact:**
  - Until the Google Cloud project passes the YouTube API Compliance Audit, `publish_youtube` uploads will remain `private` on YouTube and require flipping visibility manually in YouTube Studio (or completing the audit).
  - Track `youtube_audit_status` (`unaudited_private_only` vs. `audited_public_enabled`) in `EngineSetting` / `/api/setup/status` and display a clear notice in the dashboard so private-locked uploads are never mistaken for public failures.

---

## 6. Dashboard Preview Without Public Links & Load on Render

- **Signed Proxy Route:** Dashboard calls `GET /api/clips/{clip_id}/preview-url` (authenticated via `Authorization: Bearer <API_AUTH_TOKEN>`) to obtain a 5-minute HMAC-signed URL `/api/media/proxy/{clip_id}?kind=video|thumb&exp=...&sig=...`.
- **Render Load (512 MB RAM):** Render caches the Drive `access_token` in memory, forwards browser `Range` headers to Drive (`files/{id}?alt=media`), and streams `256 KB` chunks via `StreamingResponse` (`206 Partial Content`). Peak memory per active preview is ~10–20 MB; Drive files remain private.

---

## 7. Cleanup & 15 GB Google Drive Quota Handling

Free Google accounts share **15 GB** across Gmail, Google Photos, and Google Drive.
- **Pre-Upload Quota Guard:** Before uploading, query `GET https://www.googleapis.com/drive/v3/about?fields=storageQuota`. Enforce `GDRIVE_MAX_USAGE_PCT=85` and `GDRIVE_MIN_FREE_MB=2048` (reserving ≥2 GB for Gmail). If below threshold, run `cleanup_storage` first; if still insufficient, fail gracefully with a `quota_warning` alert.
- **Retention (`cleanup_storage`):**
  - `streams/` (manual uploads only, since Twitch VODs are never uploaded to Drive): delete immediately once all child renders complete (or after `GDRIVE_VOD_RETENTION_HOURS=48`).
  - `clips/` & `thumbnails/`: delete after `GDRIVE_CLIP_RETENTION_DAYS=7` once all enabled `PublishJob`s are `published` or `dismissed`, keeping metadata + external URLs in Postgres.

---

## 8. Dashboard Action to Resolve `manual_review` Items

- **Backend:** `POST /api/publish-jobs/{publish_job_id}/resolve` (`dependencies=[Depends(require_api_auth)]`) accepting `{ resolution: "mark_published" | "retry_publish" | "dismiss", external_url?, external_video_id? }`:
  - `mark_published`: sets `PublishJob.status = "published"`, saves URL/ID, updates `clip.publish_status = "published"`, blocks future uploads.
  - `retry_publish`: transitions `manual_review` → `failed`, resets `clip.publish_status = "queued"`, and re-enqueues `publish_youtube` / `publish_twitch` (if `clip.approval_status == "approved"`).
  - `dismiss`: sets `PublishJob.status = "dismissed"` and `clip.publish_status = "dismissed"`.
- **Frontend (`frontend/src/App.tsx`):** On any `manual_review` job/clip, show a warning (*"Check YouTube/Twitch before retrying"*) and buttons for **Confirm Published** (with optional URL input), **Not Published — Retry**, and **Dismiss**.

---

## 9. Public-Repo Runner Specs & Free-Tier Limits

Per [GitHub-hosted runners reference](https://docs.github.com/en/actions/using-github-hosted-runners/using-github-hosted-runners/about-github-hosted-runners#standard-github-hosted-runners-for-public-repositories):

| Resource | Specification / Limit | Impact & Mitigation |
| :--- | :--- | :--- |
| **GHA `ubuntu-latest` (Public Repo)** | **4 CPU cores (x64), 16 GB RAM, 14 GB SSD**, unlimited free minutes (up to 20 concurrent jobs) | Plenty of RAM for FFmpeg 1080p/720p renders; `14 GB` SSD requires `yt-dlp` height cap (`<=720p`/`1080p`) and deleting the local VOD after each job. |
| **Google Drive Free Tier** | 15 GB shared with Gmail/Photos | Twitch VODs stay off Drive; 2 GB Gmail reserve + auto-cleanup. |
| **Render Free Web Service** | 512 MB RAM, sleeps after 15 min idle | No FFmpeg or `yt-dlp` runs on Render; chunked proxy keeps RAM ~10–20 MB. |
| **YouTube Data API** | 10,000 units/day; unaudited post–July 28, 2020 projects locked to `private` | ~6 uploads/day; complete YouTube API Audit to unlock `public` API uploads. |

---

## 10. Phased Implementation Plan

1. **Phase A (Next — small, isolated):** Implement **only** `POST /api/publish-jobs/{id}/resolve`, the dashboard `manual_review` resolution UI controls, and automated tests.
2. **Phase B:** Add the separate Google Drive OAuth grant (`/api/auth/gdrive/login`, `/callback`, `drive.file` scope, `gdrive_refresh_token` in `EngineSetting`) + `youtube_audit_status` visibility in `/api/setup/status`.
3. **Phase C:** Build the Drive resumable chunked storage client (8 MB upload / 256 KB stream download, `hlbk-creator-engine` folders, 15 GB quota check, `cleanup_storage`, stream-through manual uploads).
4. **Phase D:** Convert `sync_twitch_vods` to metadata-only on Render, add `/api/worker/gha-claim`, `/gha-renew`, `/gha-complete`, and add the GHA `yt-dlp` + render workflow.
5. **Phase E:** Add authenticated `/api/media/proxy/{clip_id}` preview streaming on Render and run end-to-end verification.
