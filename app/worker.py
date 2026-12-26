# app/worker.py
"""
Background worker: runs approved campaigns on the devices.

    python worker.py

Every few seconds it:
  - records its own heartbeat (so the admin can see it is alive),
  - frees devices held by runs whose process died (no heartbeat),
  - starts scheduled campaigns that are due, if their devices are free,
  - passes stop requests to running campaigns and closes finished ones.

Each campaign runs in its own thread with its own engine instance, so several
campaigns can run at once on different devices. Only one worker may run at a
time (a PostgreSQL advisory lock enforces it).
"""
import logging
import os
import signal
import socket
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Optional

from sqlalchemy import text

from app.automation.engine import ACTION_ORDER, EnhancedFacebookCommentBot
from app.config import get_settings
from app.database import engine, get_session
from app.models import AutomationRun, Campaign, CampaignStatus as S, PostAction, WorkerStatus
from app.services import campaigns as svc
from app.services.runs import (
    Heartbeat, acquire_devices, describe_busy, ensure_devices, mark_run_interrupted, release_devices,
    release_stale_locks,
)

logger = logging.getLogger("worker")

ADVISORY_LOCK_ID = 7_342_001
TICK_SECONDS = 3


@dataclass
class Job:
    campaign_id: int
    run_id: int
    bot: EnhancedFacebookCommentBot
    thread: Optional[threading.Thread] = None
    heartbeat: Optional[Heartbeat] = None
    stop_sent: bool = field(default=False)

    def alive(self) -> bool:
        return bool(self.thread and self.thread.is_alive())


class Worker:
    def __init__(self, inline: bool = False, session_factory=get_session, bot_factory=EnhancedFacebookCommentBot):
        """inline=True runs campaigns synchronously inside tick() (used by tests)"""
        self.inline = inline
        self.session_factory = session_factory
        self.bot_factory = bot_factory
        self.jobs: Dict[int, Job] = {}
        self.status_id: Optional[int] = None
        self._lock_conn = None
        self._stopping = False

    # ---------------- lifecycle ----------------

    def acquire_single_instance_lock(self) -> bool:
        self._lock_conn = engine.connect()
        got = self._lock_conn.execute(text("SELECT pg_try_advisory_lock(:id)"), {"id": ADVISORY_LOCK_ID}).scalar()
        if not got:
            self._lock_conn.close()
            self._lock_conn = None
        return bool(got)

    def startup(self) -> None:
        db = self.session_factory()
        try:
            now = datetime.now()
            # keep only this worker's row
            db.query(WorkerStatus).delete(synchronize_session=False)
            row = WorkerStatus(hostname=socket.gethostname(), pid=os.getpid(), started_at=now, heartbeat_at=now)
            db.add(row)
            db.flush()
            self.status_id = row.id
            # This is the only worker, so any campaign run still marked live belongs to a dead worker
            orphans = db.query(AutomationRun).filter(
                AutomationRun.kind == "campaign", AutomationRun.status.in_(("scheduled", "running"))).all()
            for run in orphans:
                logger.warning(f"Run {run.id} of campaign {run.campaign_id} was left running by a previous worker")
                mark_run_interrupted(db, run, "Interrupted (the worker stopped)")
                self._close_campaign(db, run, forced_status=S.INTERRUPTED)
            db.commit()
        finally:
            db.close()

    def shutdown(self) -> None:
        """Ask running campaigns to stop; they are finished on the next start if still running"""
        self._stopping = True
        for job in self.jobs.values():
            job.bot.stop_requested = True
        for job in self.jobs.values():
            if job.thread:
                job.thread.join(timeout=30)
        self.check_jobs()
        if self._lock_conn is not None:
            self._lock_conn.close()

    def run_forever(self) -> None:
        self.startup()
        logger.info("Worker started")
        while not self._stopping:
            try:
                self.tick()
            except Exception:
                logger.exception("Worker tick failed")
            time.sleep(TICK_SECONDS)

    # ---------------- one cycle ----------------

    def tick(self) -> None:
        db = self.session_factory()
        try:
            if self.status_id:
                db.query(WorkerStatus).filter(WorkerStatus.id == self.status_id).update(
                    {WorkerStatus.heartbeat_at: datetime.now()}, synchronize_session=False)
            # Automation-page runs whose web process died. Campaign runs belong to this worker.
            for run in release_stale_locks(db, kinds=["manual"]):
                logger.info(f"Freed devices of dead manual run {run.id}")
            db.commit()

            due = db.query(Campaign).filter(
                Campaign.status == S.SCHEDULED,
                (Campaign.scheduled_for.is_(None)) | (Campaign.scheduled_for <= datetime.now()),
            ).order_by(Campaign.scheduled_for.nullsfirst(), Campaign.id).all()
            due_ids = [c.id for c in due if c.id not in self.jobs]
        finally:
            db.close()

        for cid in due_ids:
            try:
                self.start_campaign(cid)
            except Exception:
                logger.exception(f"Could not start campaign {cid}")
        self.check_jobs()

    # ---------------- starting ----------------

    def start_campaign(self, campaign_id: int) -> None:
        db = self.session_factory()
        try:
            campaign = db.query(Campaign).filter(Campaign.id == campaign_id).with_for_update().first()
            if not campaign or campaign.status != S.SCHEDULED:
                db.rollback()
                return
            plan = campaign.proposed_plan or {}
            pairs = svc.retry_pairs(db, campaign) if campaign.retry_only else svc.planned_pairs(campaign)
            if not pairs:
                svc.system_transition(db, campaign, svc.outcome_status(db, campaign), "Nothing left to run")
                campaign.retry_only = False
                campaign.finished_at = datetime.now()
                db.commit()
                return

            comment_by_ip = {d["device_ip"]: d.get("comment") for d in plan.get("devices", [])}
            ips = list(dict.fromkeys(ip for ip, _ in pairs))
            devices = ensure_devices(db, ips)
            now = datetime.now()
            run = AutomationRun(kind="campaign", campaign_id=campaign.id, status="running", start_time=now,
                                heartbeat_at=now, total_comments=len(pairs))
            db.add(run)
            db.flush()

            busy = acquire_devices(db, run.id, ips)
            if busy:
                db.rollback()
                self._set_waiting(campaign_id, f"Waiting for busy devices: {describe_busy(db, busy)}")
                return

            for ip, action in pairs:
                db.add(PostAction(run_id=run.id, device_id=devices[ip].id, action_type=action,
                                  text=comment_by_ip.get(ip) if action == "comment"
                                  else plan.get("share_text") if action == "share" else None,
                                  post_url=campaign.post_url, status="pending"))
            campaign.waiting_reason = None
            campaign.stop_requested = False
            campaign.started_at = campaign.started_at or now
            campaign.finished_at = None
            n_act = f"{len(pairs)} action{'s' if len(pairs) != 1 else ''}"
            n_dev = f"{len(ips)} device{'s' if len(ips) != 1 else ''}"
            note = f"Retrying {n_act}" if campaign.retry_only else f"{n_act} on {n_dev}"
            svc.system_transition(db, campaign, S.RUNNING, note)
            db.commit()

            device_items = [{"device_ip": ip, "device_id": devices[ip].id} for ip in ips]
            actions = [a for a in ACTION_ORDER if any(a == act for _, act in pairs)]
            job = Job(campaign_id=campaign.id, run_id=run.id, bot=self.bot_factory())
            kwargs = dict(
                run_id=run.id, post_url=campaign.post_url, actions=actions, devices=device_items,
                share_text=plan.get("share_text"), action_delays=plan.get("action_delays") or {},
                device_delay_min=plan.get("device_delay_min"), device_delay_max=plan.get("device_delay_max"),
                spread_minutes=plan.get("spread_minutes"), start_at=None,
            )
            logger.info(f"Starting campaign {campaign.id} (run {run.id}): {note}")
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        self.jobs[campaign_id] = job
        if self.inline:
            job.bot.run_post_actions(**kwargs)
        else:
            job.heartbeat = Heartbeat(job.run_id).start()
            job.thread = threading.Thread(target=job.bot.run_post_actions, kwargs=kwargs, daemon=True,
                                          name=f"campaign-{campaign_id}")
            job.thread.start()

    def _set_waiting(self, campaign_id: int, reason: str) -> None:
        db = self.session_factory()
        try:
            campaign = db.get(Campaign, campaign_id)
            if campaign and campaign.waiting_reason != reason:
                campaign.waiting_reason = reason
                db.commit()
                logger.info(f"Campaign {campaign_id}: {reason}")
        finally:
            db.close()

    # ---------------- running / finishing ----------------

    def check_jobs(self) -> None:
        for cid, job in list(self.jobs.items()):
            if job.alive():
                if not job.stop_sent:
                    db = self.session_factory()
                    try:
                        c = db.get(Campaign, cid)
                        if c is None or c.stop_requested:
                            job.bot.stop_requested = True
                            job.stop_sent = True
                            logger.info(f"Stop requested for campaign {cid}")
                    finally:
                        db.close()
                continue
            self.finish_job(job)
            del self.jobs[cid]

    def finish_job(self, job: Job) -> None:
        if job.heartbeat:
            job.heartbeat.stop()
        db = self.session_factory()
        try:
            run = db.get(AutomationRun, job.run_id)
            if run.status in ("scheduled", "running", "failed"):
                # crashed inside the engine: nothing more will happen to these actions
                db.query(PostAction).filter(PostAction.run_id == run.id, PostAction.status == "processing").update(
                    {PostAction.status: "unknown", PostAction.error_message: "Run crashed during this action"},
                    synchronize_session=False)
                db.query(PostAction).filter(PostAction.run_id == run.id, PostAction.status == "pending").update(
                    {PostAction.status: "skipped", PostAction.error_message: "Run crashed"}, synchronize_session=False)
                if run.status != "failed":
                    run.status = "failed"
                run.end_time = run.end_time or datetime.now()
            release_devices(db, run.id)
            # Stopped because the worker is shutting down (not by the admin): mark it interrupted
            campaign = db.get(Campaign, run.campaign_id) if run.campaign_id else None
            forced = S.INTERRUPTED if self._stopping and campaign and not campaign.stop_requested else None
            self._close_campaign(db, run, forced_status=forced)
            db.commit()
        finally:
            db.close()

    def _close_campaign(self, db, run: AutomationRun, forced_status: Optional[str] = None) -> None:
        campaign = db.get(Campaign, run.campaign_id) if run.campaign_id else None
        if not campaign or campaign.status != S.RUNNING:
            return
        db.flush()
        if forced_status:
            status = forced_status
        elif run.status == "stopped" or campaign.stop_requested:
            status = S.STOPPED
        else:
            status = svc.outcome_status(db, campaign)
        campaign.finished_at = datetime.now()
        campaign.stop_requested = False
        svc.system_transition(db, campaign, status, svc.progress_note(svc.progress(db, campaign)))
        campaign.retry_only = False
        logger.info(f"Campaign {campaign.id} finished: {status}")


def main() -> int:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
    worker = Worker()
    if not worker.acquire_single_instance_lock():
        logger.error("Another worker is already running. Only one worker may run at a time.")
        return 1

    def on_signal(signum, frame):
        logger.info("Stopping worker (current actions finish first)...")
        worker._stopping = True

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)
    try:
        worker.run_forever()
    finally:
        worker.shutdown()
        logger.info("Worker stopped")
    return 0
