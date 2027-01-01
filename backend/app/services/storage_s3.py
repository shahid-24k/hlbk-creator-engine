"""Lightweight S3 / Cloudflare R2 persistent object storage uploader (zero extra deps)."""
from __future__ import annotations

import hashlib
import hmac
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import get_settings


def is_s3_configured() -> bool:
    s = get_settings()
    return bool(s.s3_endpoint_url and s.s3_bucket and s.s3_access_key_id and s.s3_secret_access_key)


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _get_signature_key(secret: str, date_stamp: str, region: str, service: str) -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), date_stamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def upload_file_to_s3(local_path: str, object_key: str, content_type: str = "video/mp4") -> str | None:
    """Upload a rendered clip or thumbnail to Cloudflare R2 / S3. Returns public URL if configured."""
    if not is_s3_configured():
        return None
    fp = Path(local_path)
    if not fp.is_file():
        return None

    s = get_settings()
    endpoint = s.s3_endpoint_url.rstrip("/")
    parsed = urlparse(endpoint)
    host = parsed.netloc
    region = "auto"
    service = "s3"

    now = datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")

    payload = fp.read_bytes()
    payload_hash = hashlib.sha256(payload).hexdigest()
    canonical_uri = f"/{s.s3_bucket}/{object_key.lstrip('/')}"
    canonical_headers = (
        f"content-type:{content_type}\n"
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_hash}\n"
        f"x-amz-date:{amz_date}\n"
    )
    signed_headers = "content-type;host;x-amz-content-sha256;x-amz-date"
    canonical_request = f"PUT\n{canonical_uri}\n\n{canonical_headers}\n{signed_headers}\n{payload_hash}"

    credential_scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = (
        f"AWS4-HMAC-SHA256\n{amz_date}\n{credential_scope}\n"
        + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    )
    signing_key = _get_signature_key(s.s3_secret_access_key, date_stamp, region, service)
    signature = hmac.new(signing_key, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    auth_header = (
        f"AWS4-HMAC-SHA256 Credential={s.s3_access_key_id}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    url = f"{endpoint}{canonical_uri}"
    resp = httpx.put(
        url,
        content=payload,
        headers={
            "Content-Type": content_type,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
            "Authorization": auth_header,
        },
        timeout=120.0,
    )
    resp.raise_for_status()

    if s.s3_public_base_url:
        return f"{s.s3_public_base_url.rstrip('/')}/{object_key.lstrip('/')}"
    return url
