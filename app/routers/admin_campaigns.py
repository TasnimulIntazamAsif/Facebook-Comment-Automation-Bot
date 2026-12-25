# app/routers/admin_campaigns.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from app.models import Campaign, User
from app.schemas.campaign import CampaignAdminList, CampaignAdminView, CampaignPlan, ProposeRequest, RejectRequest
from app.services import campaigns as svc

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
    }


@router.get("/{campaign_id}", response_model=CampaignAdminView)
def get(campaign_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return svc.admin_view(get_or_404(db, campaign_id), admin)


@router.put("/{campaign_id}/plan", response_model=CampaignAdminView)
def save_plan(campaign_id: int, plan: CampaignPlan, admin: User = Depends(require_admin),
              db: Session = Depends(get_db)):
    """Save the working plan. The user doesn't see it until it is proposed."""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.save_plan, db, campaign, plan, admin)
    return svc.admin_view(campaign, admin)


@router.post("/{campaign_id}/propose", response_model=CampaignAdminView)
def propose(campaign_id: int, payload: ProposeRequest, admin: User = Depends(require_admin),
            db: Session = Depends(get_db)):
    """Send the saved plan to the user for approval"""
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "propose", admin, note=payload.message)
    return svc.admin_view(campaign, admin)


@router.post("/{campaign_id}/reject", response_model=CampaignAdminView)
def reject(campaign_id: int, payload: RejectRequest, admin: User = Depends(require_admin),
           db: Session = Depends(get_db)):
    campaign = get_or_404(db, campaign_id)
    run(db, svc.transition, db, campaign, "reject", admin, note=payload.reason)
    return svc.admin_view(campaign, admin)
