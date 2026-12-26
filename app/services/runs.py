# app/services/runs.py
"""
Device locks and run liveness, shared by the web server (Automation page runs)
and the worker (campaign runs).

A device is locked to one AutomationRun at a time (devices.locked_by_run_id).
Every live run updates heartbeat_at; a run whose heartbeat has stopped for
LOCK_STALE_SECONDS is treated as dead: it is marked interrupted and its
devices are released.
"""
import logging
import threading
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database import get_session
from app.models import AutomationRun, Campaign, Device, PostAction

logger = logging.getLogger(__name__)

LOCK_STALE_SECONDS = 120
HEARTBEAT_SECONDS = 15
LIVE_RUN_STATUSES = ("scheduled", "running")
UNKNOWN_NOTE = "Interrupted while running. Check the phone to see if it happened."


def ensure_devices(db: Session, ips: Iterable[str]) -> Dict[str, Device]:
    """Device rows for these serials, creating any that don't exist yet"""
    ips = [ip.strip() for ip in ips]
    found = {d.device_ip: d for d in db.query(Device).filter(Device.device_ip.in_(ips)).all()}
    for ip in ips:
        if ip not in found:
            d = Device(device_ip=ip, device_name=f"Device_{ip.replace('.', '_')}", status="active")
            db.add(d)
            found[ip] = d
    db.flush()
    return found


def mark_run_interrupted(db: Session, run: AutomationRun, note: str = "Interrupted") -> None:
    """Close a dead run: half-done actions become 'unknown', untouched ones 'skipped', devices freed"""
    run.status = "interrupted"
    run.end_time = datetime.now()
    db.query(PostAction).filter(PostAction.run_id == run.id, PostAction.status == "processing").update(
        {PostAction.status: "unknown", PostAction.error_message: UNKNOWN_NOTE}, synchronize_session=False)
    db.query(PostAction).filter(PostAction.run_id == run.id, PostAction.status == "pending").update(
        {PostAction.status: "skipped", PostAction.error_message: note}, synchronize_session=False)
    release_devices(db, run.id)


def release_stale_locks(db: Session, kinds: Optional[Iterable[str]] = None) -> List[AutomationRun]:
    """
    Mark runs whose heartbeat stopped as interrupted and free their devices.
    Returns the runs that were interrupted (callers update their campaigns).
    """
    cutoff = datetime.now() - timedelta(seconds=LOCK_STALE_SECONDS)
    query = db.query(AutomationRun).filter(
        AutomationRun.status.in_(LIVE_RUN_STATUSES),
        or_(AutomationRun.heartbeat_at < cutoff,
            (AutomationRun.heartbeat_at.is_(None)) & (AutomationRun.start_time < cutoff)),
    )
    if kinds:
        query = query.filter(AutomationRun.kind.in_(list(kinds)))
    stale = query.all()
    for run in stale:
        logger.warning(f"Run {run.id} ({run.kind}) stopped sending heartbeats; marking it interrupted")
        mark_run_interrupted(db, run, "Interrupted (the process running it stopped)")

    # Locks held by runs that already ended (e.g. a crash between finishing and releasing)
    orphan = db.query(Device).join(AutomationRun, Device.locked_by_run_id == AutomationRun.id).filter(
        AutomationRun.status.notin_(LIVE_RUN_STATUSES)).all()
    for d in orphan:
        d.locked_by_run_id = None
        d.locked_at = None
    db.flush()
    return stale


def acquire_devices(db: Session, run_id: int, ips: Iterable[str]) -> List[str]:
    """
    Lock the devices to run_id inside the caller's transaction (SELECT ... FOR UPDATE,
    so two processes can't take the same device). Returns the busy devices, if any;
    in that case nothing is locked and the caller should roll back.
    """
    ips = [ip.strip() for ip in ips]
    rows = db.query(Device).filter(Device.device_ip.in_(ips)).with_for_update().all()
    busy = [d.device_ip for d in rows if d.locked_by_run_id and d.locked_by_run_id != run_id]
    if busy:
        return busy
    now = datetime.now()
    for d in rows:
        d.locked_by_run_id = run_id
        d.locked_at = now
    db.flush()
    return []


def release_devices(db: Session, run_id: int) -> None:
    db.query(Device).filter(Device.locked_by_run_id == run_id).update(
        {Device.locked_by_run_id: None, Device.locked_at: None}, synchronize_session=False)


def busy_devices(db: Session) -> Dict[str, dict]:
    """Which devices are locked right now, and by what"""
    rows = db.query(Device, AutomationRun).join(AutomationRun, Device.locked_by_run_id == AutomationRun.id).filter(
        AutomationRun.status.in_(LIVE_RUN_STATUSES)).all()
    titles = {}
    campaign_ids = {r.campaign_id for _, r in rows if r.campaign_id}
    if campaign_ids:
        titles = {c.id: c.title or f"Campaign #{c.id}" for c in db.query(Campaign).filter(Campaign.id.in_(campaign_ids))}
    return {
        d.device_ip: {
            "run_id": r.id, "kind": r.kind, "campaign_id": r.campaign_id,
            "label": titles.get(r.campaign_id) if r.campaign_id else "Automation page run",
        } for d, r in rows
    }


def describe_busy(db: Session, ips: Iterable[str]) -> str:
    info = busy_devices(db)
    parts = [f"{ip} ({info[ip]['label']})" if ip in info else ip for ip in ips]
    return ", ".join(parts)


class Heartbeat:
    """Background thread that keeps a run's heartbeat_at fresh while it is alive"""

    def __init__(self, run_id: int, interval: int = HEARTBEAT_SECONDS):
        self.run_id = run_id
        self.interval = interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name=f"heartbeat-run-{run_id}")

    def _beat(self) -> None:
        db = get_session()
        try:
            db.query(AutomationRun).filter(AutomationRun.id == self.run_id).update(
                {AutomationRun.heartbeat_at: datetime.now()}, synchronize_session=False)
            db.commit()
        except Exception as e:
            logger.warning(f"Heartbeat for run {self.run_id} failed: {e}")
            db.rollback()
        finally:
            db.close()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval):
            self._beat()

    def start(self) -> "Heartbeat":
        self._beat()
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
