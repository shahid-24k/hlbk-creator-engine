"""Cloud-first autonomous background worker process with automatic lease renewal."""
from __future__ import annotations

import os
import signal
import socket
import sys
import threading
import time

# Ensure backend/ is on sys.path when executed as a module or script
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings
from app.database import init_db, session_scope
from app.queue.manager import JobQueueManager
from app.services.logging_service import log_event
from app.services.pipeline import execute_job

_RUNNING = True


def _handle_sig(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def run_once(worker_id: str) -> bool:
    """Claim and process a single job with background lease renewal and ownership guard."""
    lease_sec = get_settings().job_lease_seconds
    with session_scope() as db:
        JobQueueManager.heartbeat(db, worker_id=worker_id, hostname=socket.gethostname(), active_jobs=0)
        job = JobQueueManager.claim_next(db, worker_id=worker_id, lease_seconds=lease_sec)
        if not job:
            return False
        job_id = job.id
        job_type = job.job_type
        payload_json = job.payload_json

    stop_renew = threading.Event()
    lease_lost = threading.Event()
    renew_interval = max(1.0, lease_sec / 3.0)

    def _renew_loop() -> None:
        while not stop_renew.wait(renew_interval):
            try:
                with session_scope() as rdb:
                    if not JobQueueManager.renew_lease(rdb, job_id=job_id, worker_id=worker_id, lease_seconds=lease_sec):
                        lease_lost.set()
                        break
            except Exception:
                pass

    renew_thread = threading.Thread(target=_renew_loop, daemon=True)
    renew_thread.start()

    try:
        with session_scope() as db:
            JobQueueManager.heartbeat(db, worker_id=worker_id, hostname=socket.gethostname(), active_jobs=1)
            result = execute_job(db, job_type, payload_json, job_id=job_id, worker_id=worker_id)
            if lease_lost.is_set() or not JobQueueManager.complete(db, job_id, result, worker_id=worker_id):
                raise RuntimeError(f"Worker {worker_id} lost lease for job #{job_id}; aborting completion")
    except Exception as exc:
        with session_scope() as db:
            JobQueueManager.fail(db, job_id, str(exc), worker_id=worker_id)
    finally:
        stop_renew.set()
        renew_thread.join(timeout=1.0)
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
