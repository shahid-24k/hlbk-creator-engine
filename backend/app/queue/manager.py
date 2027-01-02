"""Persistent, crash-recoverable job queue backed by SQLAlchemy."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import BackgroundJob, WorkerHeartbeat
from app.services.logging_service import log_event


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobQueueManager:
    """Manages persistent background jobs with idempotency, leases, and retries."""

    @staticmethod
    def enqueue(
        db: Session,
        job_type: str,
        payload: dict[str, Any],
        idempotency_key: str,
        priority: int = 5,
        max_attempts: int | None = None,
        delay_seconds: int = 0,
        allow_requeue_completed: bool = False,
    ) -> BackgroundJob:
        settings = get_settings()
        run_at = utcnow() + timedelta(seconds=max(0, delay_seconds))
        existing = db.scalar(
            select(BackgroundJob).where(BackgroundJob.idempotency_key == idempotency_key)
        )
        if existing:
            if existing.status in ("queued", "running"):
                return existing
            if existing.status == "completed" and not allow_requeue_completed:
                return existing
            # Re-queue failed/dead-letter jobs, or completed jobs when allow_requeue_completed=True
            existing.status = "queued"
            existing.attempts = 0
            existing.last_error = None
            existing.next_run_at = run_at
            existing.payload_json = json.dumps(payload)
            db.flush()
            return existing

        job = BackgroundJob(
            job_type=job_type,
            payload_json=json.dumps(payload),
            idempotency_key=idempotency_key,
            status="queued",
            priority=priority,
            max_attempts=max_attempts or settings.job_max_attempts,
            next_run_at=run_at,
        )
        db.add(job)
        db.flush()
        return job

    @staticmethod
    def claim_next(db: Session, worker_id: str, lease_seconds: int | None = None) -> Optional[BackgroundJob]:
        """Claim the highest-priority due job or recover an expired-lease job."""
        settings = get_settings()
        lease_sec = lease_seconds or settings.job_lease_seconds
        now = utcnow()

        stmt = (
            select(BackgroundJob)
            .where(
                or_(
                    and_(BackgroundJob.status == "queued", BackgroundJob.next_run_at <= now),
                    and_(BackgroundJob.status == "running", BackgroundJob.lease_until < now),
                )
            )
            .order_by(BackgroundJob.priority.asc(), BackgroundJob.created_at.asc())
            .limit(1)
        )
        job = db.scalar(stmt)
        if not job:
            return None

        was_stale = job.status == "running"
        job.status = "running"
        job.worker_id = worker_id
        job.attempts += 1
        job.lease_until = now + timedelta(seconds=lease_sec)
        db.flush()

        if was_stale:
            log_event(
                db,
                "WARNING",
                "queue",
                f"Recovered stale job #{job.id} ({job.job_type}) after expired lease",
                {"job_id": job.id, "worker_id": worker_id, "attempt": job.attempts},
            )
        return job

    @staticmethod
    def complete(db: Session, job_id: int, result: dict[str, Any] | None = None) -> None:
        job = db.get(BackgroundJob, job_id)
        if not job:
            return
        job.status = "completed"
        job.lease_until = None
        job.result_json = json.dumps(result or {}, default=str)
        db.flush()

    @staticmethod
    def fail(db: Session, job_id: int, error_message: str) -> str:
        job = db.get(BackgroundJob, job_id)
        if not job:
            return "missing"
        job.last_error = error_message[:2000]
        job.lease_until = None
        if job.attempts >= job.max_attempts:
            job.status = "dead_letter"
        else:
            backoff_sec = min(600, (2 ** job.attempts) * 10)
            job.status = "queued"
            job.next_run_at = utcnow() + timedelta(seconds=backoff_sec)
        db.flush()
        log_event(
            db,
            "ERROR",
            "queue",
            f"Job #{job.id} ({job.job_type}) failed (attempt {job.attempts}/{job.max_attempts}): {error_message[:300]}",
            {"job_id": job.id, "status": job.status},
        )
        return job.status

    @staticmethod
    def heartbeat(db: Session, worker_id: str, hostname: str, active_jobs: int = 0) -> None:
        hb = db.get(WorkerHeartbeat, worker_id)
        now = utcnow()
        if not hb:
            hb = WorkerHeartbeat(
                worker_id=worker_id,
                hostname=hostname,
                status="online",
                active_jobs=active_jobs,
                last_seen_at=now,
            )
            db.add(hb)
        else:
            hb.status = "online"
            hb.active_jobs = active_jobs
            hb.last_seen_at = now
        db.flush()
