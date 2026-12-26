# app/routers/admin_campaigns.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from datetime import datetime

from app.models import AutomationRun, Campaign, CampaignStatus, PostAction, User
from app.schemas.campaign import (
    CampaignAdminList, CampaignAdminView, CampaignPlan, CampaignResults, MessageRequest, ProposeRequest, RejectRequest,
    RetryOptions, RetryRequest, StartRequest,
)
from app.services import campaigns as svc
from app.services.runs import busy_devices
from app.services.worker_status import worker_info

router = APIRouter(prefix="/api/admin/campaigns", tags=["Admin: Campaigns"])


def get_or_404(db: Session, campaign_id: int) -> Campaign:
    campaign = db.get(Campaign, campaign_id)
    if not campaign:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return campaign


def run(db: Session, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except svc.CampaignError as e:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(e))
    db.commit()


@router.get("", response_model=CampaignAdminList)
def list_campaigns(status_filter: Optional[str] = None, q: Optional[str] = None,
                   admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """All campaigns. ?status_filter=submitted, or ?status_filter=attention for everything that needs the admin."""
    query = db.query(Campaign).join(User, Campaign.user_id == User.id)
    if status_filter == "attention":
        query = query.filter(Campaign.status.in_(svc.NEEDS_ADMIN))
    elif status_filter == "finished":
        query = query.filter(Campaign.status.in_(svc.FINISHED))
    elif status_filter:
        query = query.filter(Campaign.status == status_filter)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(User.email).like(like), func.lower(User.name).like(like),
                                 func.lower(Campaign.title).like(like), func.lower(Campaign.post_url).like(like)))
    rows = query.order_by(Campaign.updated_at.desc()).all()
    counts = dict(db.query(Campaign.status, func.count(Campaign.id)).group_by(Campaign.status).all())
    return {
        "campaigns": [{
            "id": c.id, "user": svc.owner_payload(c), "title": c.title, "post_url": c.post_url,
            "status": c.status, "requested_actions": c.requested_actions or [],
            "requested_quantity": c.requested_quantity, "created_at": c.created_at, "updated_at": c.updated_at,
        } for c in rows],
        "counts": {**counts, "total": sum(counts.values())},
        "needs_attention": sum(counts.get(s, 0) for s in svc.NEEDS_ADMIN),
        "worker": worker_info(db),
    }


@router.get("/{campaign_id}", response_model=CampaignAdminView)
def get(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return svc.admin_view(get_or_404(db, campaign_id), admin, db)


@router.put("/{campaign_id}/plan", response_model=CampaignAdminView)
def save_plan(campaign_id: int, plan: CampaignPlan, admin: User = Depends(require_admin),
              db: Session = Depends(get_db)):
    """Save the working plan. The user doesn't see it until it is proposed."""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.save_plan, db, campaign, plan, admin)
    return svc.admin_view(campaign, admin, db)


@router.post("/{campaign_id}/propose", response_model=CampaignAdminView)
def propose(campaign_id: int, payload: ProposeRequest, admin: User = Depends(require_admin),
            db: Session = Depends(get_db)):
    """Send the saved plan to the user for approval"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "propose", admin, note=payload.message)
    return svc.admin_view(campaign, admin, db)


@router.post("/{campaign_id}/reject", response_model=CampaignAdminView)
def reject(campaign_id: int, payload: RejectRequest, admin: User = Depends(require_admin),
           db: Session = Depends(get_db)):
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "reject", admin, note=payload.reason)
    return svc.admin_view(campaign, admin, db)


@router.post("/{campaign_id}/message", response_model=CampaignAdminView)
def message(campaign_id: int, payload: MessageRequest, admin: User = Depends(require_admin),
            db: Session = Depends(get_db)):
    """Tell the owner something about this campaign, e.g. why it couldn't be done"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.send_message, db, campaign, admin, payload.message)
    return svc.admin_view(campaign, admin, db)


# ---------------- running ----------------

@router.post("/{campaign_id}/start", response_model=CampaignAdminView)
def start(campaign_id: int, payload: StartRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Hand an approved campaign to the worker: now, or at the plan's start time"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "start", admin, scheduled_for=_when(campaign, payload.when))
    return svc.admin_view(campaign, admin, db)


@router.post("/{campaign_id}/retry", response_model=CampaignAdminView)
def retry(campaign_id: int, payload: RetryRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Run the failed and skipped actions again, on the same or other devices
    (never the ones that may already have happened)"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "retry", admin, scheduled_for=_when(campaign, payload.when),
        devices=payload.devices)
    return svc.admin_view(campaign, admin, db)


@router.get("/{campaign_id}/retry-options", response_model=RetryOptions)
def retry_options(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """What is left to do, and which devices can do it"""
    return svc.retry_options(db, get_or_404(db, campaign_id))


@router.post("/{campaign_id}/unschedule", response_model=CampaignAdminView)
def unschedule(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    campaign = get_or_404(db, campaign_id)
    run(db, svc.unschedule, db, campaign, admin)
    return svc.admin_view(campaign, admin, db)


@router.post("/{campaign_id}/stop", response_model=CampaignAdminView)
def stop(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Ask the worker to stop after the action it is doing now"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.request_stop, db, campaign, admin)
    return svc.admin_view(campaign, admin, db)


@router.get("/{campaign_id}/results", response_model=CampaignResults)
def results(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Per device and action: the latest result across all runs"""
    campaign = get_or_404(db, campaign_id)
    latest = svc.latest_results(db, campaign)
    rows = []
    for ip, action in svc.planned_pairs(campaign):
        r = latest.get((ip, action))
        rows.append({
            "device_ip": ip, "action": action,
            "status": r.status if r else "pending",
            "error": r.error_message if r else None,
            "executed_at": r.executed_at if r else None,
            "run_id": r.run_id if r else None,
        })
    runs = db.query(AutomationRun).filter(AutomationRun.campaign_id == campaign.id).order_by(AutomationRun.id.desc()).all()
    counts = dict(db.query(PostAction.run_id, func.count(PostAction.id))
                  .filter(PostAction.run_id.in_([r.id for r in runs] or [0])).group_by(PostAction.run_id).all())
    return {
        "rows": rows,
        "runs": [{"id": r.id, "status": r.status, "start_time": r.start_time, "end_time": r.end_time,
                  "actions": counts.get(r.id, 0)} for r in runs],
        "busy_devices": busy_devices(db),
    }


def _when(campaign: Campaign, when: str):
    if when == "now":
        return None
    start_at = (campaign.proposed_plan or {}).get("start_at")
    if not start_at:
        raise HTTPException(status_code=400, detail="The plan has no start time; use Start now")
    start = datetime.fromisoformat(start_at)
    if start <= datetime.now():
        raise HTTPException(status_code=400, detail="The plan's start time has passed; use Start now")
    return start
