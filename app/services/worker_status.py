# app/services/worker_status.py
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.models import WorkerStatus

# The worker updates its row every few seconds; older than this means it isn't running
WORKER_ALIVE_SECONDS = 30


def worker_info(db: Session) -> Optional[dict]:
    row = db.query(WorkerStatus).order_by(WorkerStatus.heartbeat_at.desc()).first()
    if not row:
        return {"alive": False, "last_seen": None, "hostname": None, "pid": None}
    alive = row.heartbeat_at > datetime.now() - timedelta(seconds=WORKER_ALIVE_SECONDS)
    return {"alive": alive, "last_seen": row.heartbeat_at, "hostname": row.hostname, "pid": row.pid,
            "started_at": row.started_at}
