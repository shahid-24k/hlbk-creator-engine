"""Cloud-first autonomous background worker process."""
from __future__ import annotations

import os
import signal
import socket
import sys
import time

# Ensure backend/ is on sys.path when executed as a module or script
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import init_db, session_scope
from app.queue.manager import JobQueueManager
from app.services.logging_service import log_event
from app.services.pipeline import execute_job

_RUNNING = True


def _handle_sig(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def run_once(worker_id: str) -> bool:
    """Claim and process a single job from the persistent queue. Returns True if a job ran."""
    with session_scope() as db:
        JobQueueManager.heartbeat(db, worker_id=worker_id, hostname=socket.gethostname(), active_jobs=0)
        job = JobQueueManager.claim_next(db, worker_id=worker_id)
        if not job:
            return False
        job_id = job.id
        job_type = job.job_type
        payload_json = job.payload_json

    try:
        with session_scope() as db:
            JobQueueManager.heartbeat(db, worker_id=worker_id, hostname=socket.gethostname(), active_jobs=1)
            result = execute_job(db, job_type, payload_json)
            JobQueueManager.complete(db, job_id, result)
    except Exception as exc:
        with session_scope() as db:
            JobQueueManager.fail(db, job_id, str(exc))
    return True


def main() -> None:
    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    init_db()
    worker_id = f"worker-{socket.gethostname()}-{os.getpid()}"
    with session_scope() as db:
        log_event(db, "INFO", "worker", f"Cloud worker {worker_id} started")

    while _RUNNING:
        worked = run_once(worker_id)
        if not worked:
            time.sleep(2.0)

    with session_scope() as db:
        log_event(db, "INFO", "worker", f"Cloud worker {worker_id} stopped cleanly")


if __name__ == "__main__":
    main()
