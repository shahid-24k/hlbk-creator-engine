"""Persistent, crash-recoverable job queue backed by SQLAlchemy."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import and_, or_, select, update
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
        """Claim the highest-priority due job atomically (SKIP LOCKED on Postgres, conditional UPDATE everywhere)."""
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
        if db.bind is not None and db.bind.dialect.name == "postgresql":
            stmt = stmt.with_for_update(skip_locked=True)

        candidate = db.scalar(stmt)
        if not candidate:
            return None

        was_stale = candidate.status == "running"
        prev_status = candidate.status
        prev_attempts = candidate.attempts

        upd = (
            update(BackgroundJob)
            .where(
                BackgroundJob.id == candidate.id,
                BackgroundJob.status == prev_status,
                BackgroundJob.attempts == prev_attempts,
            )
            .values(
                status="running",
                worker_id=worker_id,
                attempts=prev_attempts + 1,
                lease_until=now + timedelta(seconds=lease_sec),
                updated_at=now,
            )
        )
        res = db.execute(upd)
        if res.rowcount != 1:
            return None
        db.expire(candidate)
        job = db.get(BackgroundJob, candidate.id)

        if was_stale and job is not None:
            log_event(
                db,
                "WARNING",
                "queue",
                f"Recovered stale job #{job.id} ({job.job_type}) after expired lease",
                {"job_id": job.id, "worker_id": worker_id, "attempt": job.attempts},
            )
        return job

    @staticmethod
    def renew_lease(db: Session, job_id: int, worker_id: str, lease_seconds: int | None = None) -> bool:
        """Extend lease_until only if this worker still owns the running job."""
        settings = get_settings()
        lease_sec = lease_seconds or settings.job_lease_seconds
        now = utcnow()
        res = db.execute(
            update(BackgroundJob)
            .where(
                BackgroundJob.id == job_id,
                BackgroundJob.status == "running",
                BackgroundJob.worker_id == worker_id,
            )
            .values(lease_until=now + timedelta(seconds=lease_sec), updated_at=now)
        )
        db.flush()
        return res.rowcount == 1

    @staticmethod
    def owns_lease(db: Session, job_id: int, worker_id: str) -> bool:
        """Return True only if this worker still holds a valid active lease on job_id."""
        job = db.get(BackgroundJob, job_id)
        if not job or job.status != "running" or job.worker_id != worker_id:
            return False
        if job.lease_until is None:
            return True
        lease_dt = job.lease_until
        if lease_dt.tzinfo is None:
            lease_dt = lease_dt.replace(tzinfo=timezone.utc)
        return lease_dt >= utcnow()

    @staticmethod
    def complete(db: Session, job_id: int, result: dict[str, Any] | None = None, worker_id: str | None = None) -> bool:
        """Mark job completed only if caller still owns the lease (when worker_id is provided)."""
        now = utcnow()
        conds = [BackgroundJob.id == job_id, BackgroundJob.status == "running"]
        if worker_id is not None:
            conds.append(BackgroundJob.worker_id == worker_id)
        res = db.execute(
            update(BackgroundJob)
            .where(*conds)
            .values(
                status="completed",
                lease_until=None,
                result_json=json.dumps(result or {}, default=str),
                updated_at=now,
            )
        )
        db.flush()
        return res.rowcount == 1

    @staticmethod
    def fail(db: Session, job_id: int, error_message: str, worker_id: str | None = None) -> str:
        job = db.get(BackgroundJob, job_id)
        if not job:
            return "missing"
        if worker_id is not None and (job.status != "running" or job.worker_id != worker_id):
            return "lost_lease"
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
