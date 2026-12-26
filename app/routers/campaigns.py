# app/routers/campaigns.py
"""Campaign API for users. Every query is limited to the logged-in user's own campaigns."""
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.deps import require_active_user
from app.database import get_db
from app.limiter import limiter
from app.models import Campaign, User
from app.schemas.campaign import (
    ApproveRequest, CampaignCreate, CampaignUpdate, CampaignUserListItem, CampaignUserView, ChangeRequest,
)
from app.services import campaigns as svc

router = APIRouter(prefix="/api/campaigns", tags=["Campaigns"])


def own_campaign(db: Session, campaign_id: int, user: User) -> Campaign:
    """404 (not 403) for someone else's campaign, so ids can't be probed"""
    campaign = db.query(Campaign).filter(Campaign.id == campaign_id, Campaign.user_id == user.id).first()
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


@router.get("", response_model=List[CampaignUserListItem])
def list_my_campaigns(user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    rows = db.query(Campaign).filter(Campaign.user_id == user.id).order_by(Campaign.created_at.desc()).all()
    return [{
        "id": c.id, "title": c.title, "post_url": c.post_url, "status": c.status,
        "requested_actions": c.requested_actions or [], "created_at": c.created_at, "updated_at": c.updated_at,
        "can_delete": c.status not in svc.NOT_DELETABLE,
    } for c in rows]


@router.post("", response_model=CampaignUserView, status_code=status.HTTP_201_CREATED)
@limiter.limit("10/minute")
def create(request: Request, payload: CampaignCreate, user: User = Depends(require_active_user),
           db: Session = Depends(get_db)):
    """Send a new campaign request to the admin"""
    campaign = svc.create_campaign(db, user, payload)
    db.commit()
    db.refresh(campaign)
    return svc.user_view(campaign, user, db)


@router.get("/{campaign_id}", response_model=CampaignUserView)
def get(campaign_id: int, user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    return svc.user_view(own_campaign(db, campaign_id, user), user, db)


@router.put("/{campaign_id}", response_model=CampaignUserView)
def update(campaign_id: int, payload: CampaignUpdate, user: User = Depends(require_active_user),
           db: Session = Depends(get_db)):
    """Edit the request (only while submitted or after asking for changes)"""
    campaign = own_campaign(db, campaign_id, user)
    run(db, svc.update_request, db, campaign, user, payload)
    return svc.user_view(campaign, user, db)


@router.delete("/{campaign_id}")
def delete(campaign_id: int, user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    """Delete the campaign for good (not while it is scheduled or running)"""
    run(db, svc.delete_campaign, db, own_campaign(db, campaign_id, user), user)
    return {"message": "Campaign deleted"}


@router.post("/{campaign_id}/approve", response_model=CampaignUserView)
def approve(campaign_id: int, payload: ApproveRequest, user: User = Depends(require_active_user),
            db: Session = Depends(get_db)):
    campaign = own_campaign(db, campaign_id, user)
    run(db, svc.transition, db, campaign, "approve", user, version=payload.version)
    return svc.user_view(campaign, user, db)


@router.post("/{campaign_id}/request-changes", response_model=CampaignUserView)
def request_changes(campaign_id: int, payload: ChangeRequest, user: User = Depends(require_active_user),
                    db: Session = Depends(get_db)):
    campaign = own_campaign(db, campaign_id, user)
    run(db, svc.transition, db, campaign, "request_changes", user, note=payload.note)
    return svc.user_view(campaign, user, db)


@router.post("/{campaign_id}/cancel", response_model=CampaignUserView)
def cancel(campaign_id: int, user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    campaign = own_campaign(db, campaign_id, user)
    run(db, svc.transition, db, campaign, "cancel", user)
    return svc.user_view(campaign, user, db)
