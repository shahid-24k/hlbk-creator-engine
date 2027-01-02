"""Standalone YouTube Data API v3 OAuth 2.0 + resumable upload demo script.

Reads credentials strictly from environment variables and always uploads with
privacyStatus="private". Does not run automatically unless invoked directly.

Required environment variables:
  YOUTUBE_CLIENT_ID
  YOUTUBE_CLIENT_SECRET

Optional environment variables:
  YOUTUBE_REFRESH_TOKEN   (if omitted, launches a local loopback OAuth flow)
  YOUTUBE_REDIRECT_URI    (defaults to http://127.0.0.1:8765/callback)

Usage:
  python scripts/youtube_upload_demo.py path/to/video.mp4 --title "Demo Upload"
"""
from __future__ import annotations

import argparse
import http.server
import os
import sys
import urllib.parse
import webbrowser
from pathlib import Path

import httpx

OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
SCOPE = "https://www.googleapis.com/auth/youtube.upload"
CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB (multiple of 256 KB)


def _require_env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return val


def _run_loopback_oauth(client_id: str, client_secret: str, redirect_uri: str) -> str:
    parsed = urllib.parse.urlparse(redirect_uri)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8765
    result: dict[str, str] = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in qs:
                result["code"] = qs["code"][0]
                body = b"Authorization complete. You can close this window."
                self.send_response(200)
            else:
                result["error"] = qs.get("error", ["unknown_error"])[0]
                body = b"Authorization failed."
                self.send_response(400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A003
            return

    auth_params = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
        }
    )
    auth_url = f"{OAUTH_AUTH_URL}?{auth_params}"
    print(f"Open this URL in your browser to authorize:\n{auth_url}")
    webbrowser.open(auth_url)

    server = http.server.HTTPServer((host, port), _Handler)
    server.handle_request()
    server.server_close()

    if "code" not in result:
        raise RuntimeError(f"OAuth failed: {result.get('error', 'no code received')}")

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            OAUTH_TOKEN_URL,
            data={
                "code": result["code"],
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        tokens = resp.json()
    return str(tokens["access_token"])


def _refresh_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    with httpx.Client(timeout=30.0) as client:
        resp = client.post(
            OAUTH_TOKEN_URL,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return str(resp.json()["access_token"])


def resumable_upload(
    file_path: Path,
    access_token: str,
    title: str,
    description: str,
) -> dict[str, object]:
    if not file_path.is_file():
        raise FileNotFoundError(f"Video file not found: {file_path}")

    total_bytes = file_path.stat().st_size
    if total_bytes <= 0:
        raise ValueError("Video file is empty")

    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "categoryId": "20",
        },
        "status": {
            "privacyStatus": "private",
        },
    }

    with httpx.Client(timeout=120.0) as client:
        init_resp = client.post(
            YOUTUBE_UPLOAD_URL,
            params={"uploadType": "resumable", "part": "snippet,status"},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(total_bytes),
                "X-Upload-Content-Type": "video/mp4",
            },
            json=metadata,
        )
        init_resp.raise_for_status()
        upload_url = init_resp.headers["Location"]

        offset = 0
        with file_path.open("rb") as fh:
            while offset < total_bytes:
                chunk = fh.read(CHUNK_SIZE)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                put_resp = client.put(
                    upload_url,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total_bytes}",
                        "Content-Type": "video/mp4",
                    },
                    content=chunk,
                )
                if put_resp.status_code == 308:
                    offset += len(chunk)
                    continue
                put_resp.raise_for_status()
                return dict(put_resp.json())

    raise RuntimeError("Upload ended without a final YouTube response")


def main() -> int:
    parser = argparse.ArgumentParser(description="Standalone YouTube private resumable upload demo")
    parser.add_argument("video", type=Path, help="Path to local MP4 file")
    parser.add_argument("--title", default="HLBK Creator Engine Audit Demo", help="Video title")
    parser.add_argument(
        "--description",
        default="Private demo upload via YouTube Data API v3.",
        help="Video description",
    )
    args = parser.parse_args()

    client_id = _require_env("YOUTUBE_CLIENT_ID")
    client_secret = _require_env("YOUTUBE_CLIENT_SECRET")
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()
    redirect_uri = os.environ.get("YOUTUBE_REDIRECT_URI", "http://127.0.0.1:8765/callback").strip()

    if refresh_token:
        access_token = _refresh_access_token(client_id, client_secret, refresh_token)
    else:
        access_token = _run_loopback_oauth(client_id, client_secret, redirect_uri)

    result = resumable_upload(args.video, access_token, args.title, args.description)
    vid = result.get("id")
    print(f"Uploaded private video: id={vid} url=https://youtu.be/{vid}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
