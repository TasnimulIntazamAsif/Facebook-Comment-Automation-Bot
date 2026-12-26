# app/routers/admin_overview.py
"""Admin dashboard numbers and the audit log."""
from datetime import date, datetime, timedelta
from typing import List, Optional

from fastapi import APIRouter, Depends
from sqlalchemy import cast, func, or_, String
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from app.models import AuditLog, AutomationRun, Campaign, PostAction, User
from app.services import campaigns as campaign_svc
from app.services.devices import configured_devices
from app.services.runs import busy_devices
from app.services.worker_status import worker_info

router = APIRouter(prefix="/api/admin", tags=["Admin: Overview"])

ACTION_LABELS = {
    "user.create": "Account created",
    "user.approve": "Account approved",
    "user.reject": "Account rejected",
    "user.suspend": "Account suspended",
    "user.reactivate": "Account reactivated",
    "user.delete": "Account deleted",
    "user.role": "Role changed",
    "user.set_password": "Password changed",
    "user.password_reset_requested": "Password reset requested",
    "user.link_google": "Google linked",
    "user.make_admin": "Made admin (command line)",
    "auth.login.password": "Logged in",
    "auth.login.google": "Logged in with Google",
    "auth.login.signup": "Signed up",
    "campaign.submitted": "Campaign requested",
    "campaign.edit_request": "Campaign request edited",
    "campaign.plan_save": "Plan draft saved",
    "campaign.proposed": "Plan proposed",
    "campaign.changes_requested": "Changes requested",
    "campaign.user_approved": "Plan approved",
    "campaign.rejected": "Campaign rejected",
    "campaign.cancelled": "Campaign cancelled",
    "campaign.scheduled": "Campaign scheduled",
    "campaign.running": "Campaign started",
    "campaign.stop_requested": "Stop requested",
    "campaign.completed": "Campaign completed",
    "campaign.partial": "Campaign partly completed",
    "campaign.failed": "Campaign failed",
    "campaign.stopped": "Campaign stopped",
    "campaign.interrupted": "Campaign interrupted",
    "campaign.retry_devices": "Retry moved to other devices",
    "campaign.message": "Message sent to user",
    "campaign.deleted": "Campaign deleted by user",
    "ai.settings_update": "AI settings changed",
    "ai.rephrase": "Comments rephrased with AI",
    "auth.google_settings": "Google Sign-In settings changed",
}


def audit_items(db: Session, rows: List[AuditLog]) -> List[dict]:
    """Audit rows with readable actor / target names (loaded in batches, not per row)"""
    user_ids = {r.actor_id for r in rows if r.actor_id} | {r.target_id for r in rows if r.target_type == "user" and r.target_id}
    camp_ids = {r.target_id for r in rows if r.target_type == "campaign" and r.target_id}
    users = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids or {0}))}
    camps = {c.id: c for c in db.query(Campaign).filter(Campaign.id.in_(camp_ids or {0}))}
    out = []
    for r in rows:
        actor = users.get(r.actor_id)
        target_label = target_link = None
        if r.target_type == "user" and r.target_id:
            u = users.get(r.target_id)
            target_label = u.email if u else f"User #{r.target_id} (deleted)"
            target_link = f"/admin/users?q={u.email}" if u else None
        elif r.target_type == "campaign" and r.target_id:
            c = camps.get(r.target_id)
            target_label = (c.title or f"Campaign #{c.id}") if c else f"Campaign #{r.target_id} (deleted)"
            target_link = f"/admin/campaigns/{c.id}" if c else None
        out.append({
            "id": r.id,
            "at": r.created_at,
            "actor": {"id": actor.id, "name": actor.name, "email": actor.email} if actor else None,
            "action": r.action,
            "action_label": ACTION_LABELS.get(r.action, r.action),
            "target_type": r.target_type,
            "target_id": r.target_id,
            "target_label": target_label,
            "target_link": target_link,
            "detail": r.detail,
        })
    return out


@router.get("/audit")
def audit_log(q: Optional[str] = None, action: Optional[str] = None, actor_id: Optional[int] = None,
              target_type: Optional[str] = None, target_id: Optional[int] = None,
              since: Optional[date] = None, until: Optional[date] = None,
              page: int = 1, page_size: int = 50,
              admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Who did what. ?action=campaign. matches every campaign action (prefix)."""
    page_size = max(1, min(page_size, 200))
    page = max(1, page)
    query = db.query(AuditLog).outerjoin(User, AuditLog.actor_id == User.id)
    if action:
        query = query.filter(AuditLog.action.like(action + "%") if action.endswith(".") else AuditLog.action == action)
    if actor_id:
        query = query.filter(AuditLog.actor_id == actor_id)
    if target_type:
        query = query.filter(AuditLog.target_type == target_type)
    if target_id:
        query = query.filter(AuditLog.target_id == target_id)
    if since:
        query = query.filter(AuditLog.created_at >= datetime.combine(since, datetime.min.time()))
    if until:
        query = query.filter(AuditLog.created_at < datetime.combine(until + timedelta(days=1), datetime.min.time()))
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(AuditLog.detail).like(like), func.lower(AuditLog.action).like(like),
                                 func.lower(User.email).like(like), func.lower(User.name).like(like),
                                 cast(AuditLog.target_id, String) == q.strip()))
    total = query.count()
    rows = query.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    actions = [a for (a,) in db.query(AuditLog.action).distinct().order_by(AuditLog.action)]
    return {
        "items": audit_items(db, rows),
        "total": total,
        "page": page,
        "page_size": page_size,
        "actions": [{"value": a, "label": ACTION_LABELS.get(a, a)} for a in actions],
    }


@router.get("/dashboard")
def dashboard(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    today = datetime.combine(date.today(), datetime.min.time())
    week_start = today - timedelta(days=6)

    users = dict(db.query(User.status, func.count(User.id)).group_by(User.status).all())
    campaigns = dict(db.query(Campaign.status, func.count(Campaign.id)).group_by(Campaign.status).all())

    # Actions done today, per type and result
    today_rows = (db.query(PostAction.action_type, PostAction.status, func.count(PostAction.id))
                  .filter(PostAction.executed_at >= today).group_by(PostAction.action_type, PostAction.status).all())
    actions_today = {a: {"success": 0, "failed": 0} for a in ("like", "comment", "share")}
    for a, st, n in today_rows:
        if a in actions_today and st in ("success", "failed"):
            actions_today[a][st] += n

    # Successful actions per day for the last 7 days
    day_col = func.date(PostAction.executed_at)
    daily_rows = (db.query(day_col, PostAction.action_type, func.count(PostAction.id))
                  .filter(PostAction.executed_at >= week_start, PostAction.status == "success")
                  .group_by(day_col, PostAction.action_type).all())
    days = [(week_start + timedelta(days=i)).date() for i in range(7)]
    daily = {d: {"like": 0, "comment": 0, "share": 0} for d in days}
    for d, a, n in daily_rows:
        if d in daily and a in daily[d]:
            daily[d][a] = n
    week_failed = db.query(func.count(PostAction.id)).filter(
        PostAction.executed_at >= week_start, PostAction.status == "failed").scalar() or 0

    # Most common failure reasons this week
    reasons = (db.query(PostAction.error_message, func.count(PostAction.id).label("n"))
               .filter(PostAction.executed_at >= week_start, PostAction.status == "failed",
                       PostAction.error_message.isnot(None))
               .group_by(PostAction.error_message).order_by(func.count(PostAction.id).desc()).limit(5).all())

    live = (db.query(Campaign).filter(Campaign.status.in_(["running", "scheduled"]))
            .order_by(Campaign.status.desc(), Campaign.scheduled_for.nullsfirst()).limit(10).all())

    recent = db.query(AuditLog).order_by(AuditLog.id.desc()).limit(8).all()
    busy = busy_devices(db)

    return {
        "users": {k: users.get(k, 0) for k in ("pending", "active", "suspended", "rejected")} | {"total": sum(users.values())},
        "campaigns": {**campaigns, "total": sum(campaigns.values()),
                      "needs_attention": sum(campaigns.get(s, 0) for s in campaign_svc.NEEDS_ADMIN)},
        "actions_today": actions_today,
        "daily": [{"date": d.isoformat(), **daily[d]} for d in days],
        "week_failed": week_failed,
        "failure_reasons": [{"reason": r, "count": n} for r, n in reasons],
        "live_campaigns": [{
            "id": c.id, "title": c.title or f"Campaign #{c.id}", "status": c.status,
            "scheduled_for": c.scheduled_for, "progress": campaign_svc.progress(db, c),
        } for c in live],
        "devices": {"configured": len(configured_devices()), "busy": len(busy)},
        "worker": worker_info(db),
        "recent": audit_items(db, recent),
    }
