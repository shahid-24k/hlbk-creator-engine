"""Storage usage monitoring, quota enforcement, and temporary file cleanup."""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services.logging_service import log_event


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            fp = Path(root) / f
            try:
                total += fp.stat().st_size
            except OSError:
                pass
    return total


class StorageManager:
    """Monitors disk usage and cleans up expired temp files safely."""

    @staticmethod
    def get_usage_summary() -> dict[str, Any]:
        settings = get_settings()
        storage_path = Path(settings.storage_root)
        temp_path = Path(settings.temp_dir)

        streams_bytes = _dir_size_bytes(storage_path / "streams")
        clips_bytes = _dir_size_bytes(storage_path / "clips")
        compilations_bytes = _dir_size_bytes(storage_path / "compilations")
        thumbs_bytes = _dir_size_bytes(storage_path / "thumbnails")
        temp_bytes = _dir_size_bytes(temp_path)
        total_bytes = streams_bytes + clips_bytes + compilations_bytes + thumbs_bytes + temp_bytes
        max_bytes = int(settings.max_storage_gb * (1024 ** 3))

        return {
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 ** 2), 2),
            "max_gb": settings.max_storage_gb,
            "usage_pct": round((total_bytes / max_bytes) * 100, 2) if max_bytes > 0 else 0.0,
            "breakdown_mb": {
                "streams": round(streams_bytes / (1024 ** 2), 2),
                "clips": round(clips_bytes / (1024 ** 2), 2),
                "compilations": round(compilations_bytes / (1024 ** 2), 2),
                "thumbnails": round(thumbs_bytes / (1024 ** 2), 2),
                "temp": round(temp_bytes / (1024 ** 2), 2),
            },
        }

    @staticmethod
    def cleanup_temp_files(db: Session | None = None, max_age_hours: int | None = None) -> dict[str, Any]:
        settings = get_settings()
        age_hours = max_age_hours if max_age_hours is not None else settings.temp_retention_hours
        cutoff = time.time() - (age_hours * 3600)
        temp_path = Path(settings.temp_dir)
        removed_files = 0
        freed_bytes = 0

        if temp_path.exists():
            for root, _dirs, files in os.walk(temp_path):
                for fname in files:
                    fpath = Path(root) / fname
                    try:
                        st = fpath.stat()
                        if st.st_mtime <= cutoff:
                            size = st.st_size
                            fpath.unlink(missing_ok=True)
                            removed_files += 1
                            freed_bytes += size
                    except OSError:
                        pass

        if db is not None and removed_files > 0:
            log_event(
                db,
                "INFO",
                "storage",
                f"Cleaned {removed_files} temporary files ({round(freed_bytes / (1024**2), 2)} MB freed)",
            )
        return {"removed_files": removed_files, "freed_mb": round(freed_bytes / (1024 ** 2), 2)}
