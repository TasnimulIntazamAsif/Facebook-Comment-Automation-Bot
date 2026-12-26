# app/services/campaigns.py
"""
Campaign workflow. Every status change goes through transition(), which
enforces who may do what from which status, records a timeline event and
an audit entry, and emails the other side.

    submitted ──propose──▶ proposed ──approve──▶ user_approved
        │                    │  ▲                     │
        │reject      request │  │propose (revised)    │propose (edit after approval)
        ▼            changes ▼  │                     ▼
     rejected        changes_requested             proposed
    cancel (user): submitted / proposed / changes_requested → cancelled

Running (admin starts it, the worker runs it):

    user_approved ──start──▶ scheduled ──(worker)──▶ running ──▶ completed / partial / failed
          ▲                     │                       │              stopped / interrupted
          └────unschedule───────┘                  stop │                    │
                                                        ▼              retry │ (failed + skipped only)
                                                     stopped ─────▶ scheduled ◀┘
"""
import logging
from datetime import datetime
from typing import List, Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AutomationRun, Campaign, CampaignEvent, CampaignStatus as S, PostAction, User, UserRole, UserStatus
from app.schemas.campaign import CampaignPlan
from app.services.audit import audit
from app.services.devices import configured_devices
from app.services.email import send_email
from app.services.notifications import active_admins, notify

logger = logging.getLogger(__name__)

STATUS_LABELS = {
    S.SUBMITTED: "Submitted",
    S.PROPOSED: "Plan proposed",
    S.CHANGES_REQUESTED: "Changes requested",
    S.USER_APPROVED: "Approved",
    S.REJECTED: "Rejected",
    S.CANCELLED: "Cancelled",
    S.SCHEDULED: "Scheduled",
    S.RUNNING: "Running",
    S.COMPLETED: "Completed",
    S.PARTIAL: "Partly completed",
    S.FAILED: "Failed",
    S.STOPPED: "Stopped",
    S.INTERRUPTED: "Interrupted",
}

# action -> (who, allowed from-statuses, to-status)
TRANSITIONS = {
    "propose": ("admin", {S.SUBMITTED, S.CHANGES_REQUESTED, S.PROPOSED, S.USER_APPROVED}, S.PROPOSED),
    "reject": ("admin", {S.SUBMITTED, S.CHANGES_REQUESTED, S.PROPOSED, S.USER_APPROVED}, S.REJECTED),
    "approve": ("user", {S.PROPOSED}, S.USER_APPROVED),
    "request_changes": ("user", {S.PROPOSED}, S.CHANGES_REQUESTED),
    "cancel": ("user", {S.SUBMITTED, S.PROPOSED, S.CHANGES_REQUESTED}, S.CANCELLED),
    "start": ("admin", {S.USER_APPROVED}, S.SCHEDULED),
    "retry": ("admin", {S.PARTIAL, S.FAILED, S.STOPPED, S.INTERRUPTED}, S.SCHEDULED),
}
FINISHED = {S.COMPLETED, S.PARTIAL, S.FAILED, S.STOPPED, S.INTERRUPTED}
RUN_STATUSES = {S.SCHEDULED, S.RUNNING} | FINISHED
USER_EDITABLE = {S.SUBMITTED, S.CHANGES_REQUESTED}
ADMIN_PLANNABLE = {S.SUBMITTED, S.CHANGES_REQUESTED, S.PROPOSED, S.USER_APPROVED}
# Statuses the admin should look at
NEEDS_ADMIN = {S.SUBMITTED, S.CHANGES_REQUESTED, S.USER_APPROVED, S.INTERRUPTED}

# Rough timings used for the user's duration estimate
SECONDS_TO_OPEN_POST = 30
SECONDS_PER_ACTION = 20


class CampaignError(ValueError):
    """A request that breaks the workflow rules (bad status, invalid plan ...)"""


# ---------------- plan ----------------

def validate_plan(plan: CampaignPlan) -> None:
    """Check a plan is complete enough to send to the user. Raises CampaignError."""
    if not plan.actions:
        raise CampaignError("Choose at least one action (like, comment or share)")
    if not plan.devices:
        raise CampaignError("Choose at least one device")
    ips = [d.device_ip.strip() for d in plan.devices]
    if len(set(ips)) != len(ips):
        raise CampaignError("A device is listed more than once")
    known = set(configured_devices())
    unknown = [ip for ip in ips if ip not in known]
    if unknown:
        raise CampaignError(f"Unknown devices (not in the device list): {', '.join(unknown)}")
    if "comment" in plan.actions:
        missing = [d.device_ip for d in plan.devices if not (d.comment or "").strip()]
        if missing:
            raise CampaignError(f"Comment text missing for: {', '.join(missing)}")
    if not plan.spread_minutes and plan.device_delay_min is not None and plan.device_delay_max is not None \
            and plan.device_delay_min > plan.device_delay_max:
        raise CampaignError("Minimum gap between devices is larger than the maximum")
    if plan.start_at and plan.start_at <= datetime.now():
        raise CampaignError("The start time must be in the future")


def plan_to_json(plan: CampaignPlan) -> dict:
    data = plan.model_dump(mode="json")
    data["devices"] = [{"device_ip": d["device_ip"].strip(),
                        "comment": (d.get("comment") or "").strip() or None} for d in data["devices"]]
    if "comment" not in data["actions"]:
        for d in data["devices"]:
            d["comment"] = None
    if "share" not in data["actions"]:
        data["share_text"] = None
    data["share_text"] = (data.get("share_text") or "").strip() or None
    return data


def summarize(plan_json: Optional[dict]) -> Optional[dict]:
    """The user-safe view of a plan: counts, comment texts, timing. No device data."""
    if not plan_json:
        return None
    plan = CampaignPlan(**plan_json)
    actions = [a.value for a in plan.actions]
    n = len(plan.devices)
    delays = {k.value: v for k, v in plan.action_delays.items()}
    per_device = SECONDS_TO_OPEN_POST + sum(SECONDS_PER_ACTION + delays.get(a, 0) for a in actions)
    if plan.spread_minutes:
        estimate = plan.spread_minutes + per_device / 60
        gap_min = gap_max = None
    else:
        gap_min = plan.device_delay_min if plan.device_delay_min is not None else get_settings().comment_delay_min
        gap_max = plan.device_delay_max if plan.device_delay_max is not None else get_settings().comment_delay_max
        estimate = (n * per_device + max(n - 1, 0) * (gap_min + gap_max) / 2) / 60
    return {
        "likes": n if "like" in actions else 0,
        "comments": n if "comment" in actions else 0,
        "shares": n if "share" in actions else 0,
        "comment_texts": [d.comment for d in plan.devices if d.comment] if "comment" in actions else [],
        "share_text": plan.share_text if "share" in actions else None,
        "start_at": plan.start_at,
        "spread_minutes": plan.spread_minutes,
        "gap_seconds_min": gap_min,
        "gap_seconds_max": gap_max,
        "estimated_minutes": round(estimate, 1),
    }


def save_plan(db: Session, campaign: Campaign, plan: CampaignPlan, admin: User) -> None:
    """Save the admin's working draft (not visible to the user until proposed)"""
    if campaign.status not in ADMIN_PLANNABLE:
        raise CampaignError(f"A {STATUS_LABELS[campaign.status].lower()} campaign can't be planned")
    campaign.plan = plan_to_json(plan)
    audit(db, admin.id, "campaign.plan_save", "campaign", campaign.id)


# ---------------- transitions ----------------

def _record(db: Session, campaign: Campaign, actor: Optional[User], to_status: str, note: Optional[str]) -> None:
    """actor None = the system (worker)"""
    actor_id = actor.id if actor else None
    db.add(CampaignEvent(campaign_id=campaign.id, actor_id=actor_id, from_status=campaign.status,
                         to_status=to_status, note=note))
    audit(db, actor_id, f"campaign.{to_status}", "campaign", campaign.id, note)
    campaign.status = to_status


def transition(db: Session, campaign: Campaign, action: str, actor: User,
               note: Optional[str] = None, version: Optional[str] = None,
               scheduled_for: Optional[datetime] = None) -> None:
    """Apply a workflow action. Raises CampaignError if it isn't allowed."""
    who, allowed, to_status = TRANSITIONS[action]
    if who == "admin" and not actor.is_admin:
        raise CampaignError("Admin only")
    if who == "user" and campaign.user_id != actor.id:
        raise CampaignError("Only the campaign owner can do this")
    if campaign.status not in allowed:
        raise CampaignError(f"Can't {action.replace('_', ' ')} a campaign that is {STATUS_LABELS[campaign.status].lower()}")

    if action == "propose":
        if not campaign.plan:
            raise CampaignError("Save a plan first")
        plan = CampaignPlan(**campaign.plan)
        validate_plan(plan)
        campaign.proposed_plan = campaign.plan
        campaign.admin_message = (note or "").strip() or None
        campaign.proposed_at = datetime.now()
        campaign.approved_at = None
        campaign.reject_reason = None
    elif action == "reject":
        if not (note or "").strip():
            raise CampaignError("Give a reason for rejecting")
        campaign.reject_reason = note.strip()
    elif action == "approve":
        # Make sure the user approves the version they looked at
        if version and campaign.proposed_at and version != campaign.proposed_at.isoformat():
            raise CampaignError("The plan was updated while you were viewing it. Please review it again.")
        campaign.approved_at = datetime.now()
        campaign.change_request_note = None
    elif action == "request_changes":
        if not (note or "").strip():
            raise CampaignError("Describe what should change")
        campaign.change_request_note = note.strip()
    elif action in ("start", "retry"):
        if action == "retry" and not retry_pairs(db, campaign):
            raise CampaignError("Nothing to retry: every action either succeeded or needs checking on the phone")
        campaign.scheduled_for = scheduled_for
        campaign.retry_only = action == "retry"
        campaign.stop_requested = False
        campaign.waiting_reason = None
        if not note:
            note = f"Starts {scheduled_for:%d %b %Y %H:%M}" if scheduled_for else "Starts now"

    _record(db, campaign, actor, to_status, (note or "").strip() or None)
    _notify(db, campaign, to_status)


def create_campaign(db: Session, user: User, data) -> Campaign:
    campaign = Campaign(
        user_id=user.id,
        title=(data.title or "").strip() or None,
        post_url=data.post_url,
        sample_comments=data.sample_comments,
        requested_actions=[a.value for a in data.requested_actions],
        requested_quantity=data.requested_quantity,
        user_note=(data.user_note or "").strip() or None,
        preferred_time=data.preferred_time,
        status=S.SUBMITTED,
    )
    db.add(campaign)
    db.flush()
    db.add(CampaignEvent(campaign_id=campaign.id, actor_id=user.id, from_status=None, to_status=S.SUBMITTED))
    audit(db, user.id, "campaign.submitted", "campaign", campaign.id)
    _notify(db, campaign, S.SUBMITTED)
    return campaign


def update_request(db: Session, campaign: Campaign, user: User, data) -> None:
    if campaign.user_id != user.id:
        raise CampaignError("Only the campaign owner can do this")
    if campaign.status not in USER_EDITABLE:
        raise CampaignError("The request can only be edited before a plan is proposed, or after you asked for changes")
    campaign.title = (data.title or "").strip() or None
    campaign.post_url = data.post_url
    campaign.sample_comments = data.sample_comments
    campaign.requested_actions = [a.value for a in data.requested_actions]
    campaign.requested_quantity = data.requested_quantity
    campaign.user_note = (data.user_note or "").strip() or None
    campaign.preferred_time = data.preferred_time
    audit(db, user.id, "campaign.edit_request", "campaign", campaign.id)


# ---------------- running ----------------

def planned_pairs(campaign: Campaign) -> List[tuple]:
    """(device_ip, action) for every action in the approved plan"""
    plan = campaign.proposed_plan or {}
    return [(d["device_ip"], a) for d in plan.get("devices", []) for a in plan.get("actions", [])]


def latest_results(db: Session, campaign: Campaign) -> dict:
    """Latest PostAction for each (device_ip, action) across all of the campaign's runs"""
    rows = (db.query(PostAction).join(AutomationRun, PostAction.run_id == AutomationRun.id)
            .filter(AutomationRun.campaign_id == campaign.id).order_by(PostAction.id).all())
    latest = {}
    for r in rows:
        latest[(r.device.device_ip, r.action_type)] = r  # later rows win
    return latest


def retry_pairs(db: Session, campaign: Campaign) -> List[tuple]:
    """Planned actions to run again: failed, skipped or never tried. 'unknown' is excluded on purpose,
    so an action that may already have happened is never repeated automatically."""
    latest = latest_results(db, campaign)
    return [p for p in planned_pairs(campaign)
            if p not in latest or latest[p].status in ("failed", "skipped")]


def progress(db: Session, campaign: Campaign) -> Optional[dict]:
    """Counts per action across all runs: done / failed / skipped / unknown / waiting / total"""
    pairs = planned_pairs(campaign)
    if not pairs or campaign.status not in RUN_STATUSES:
        return None
    latest = latest_results(db, campaign)
    out = {}
    for action in ("like", "comment", "share"):
        mine = [p for p in pairs if p[1] == action]
        if not mine:
            continue
        statuses = [latest[p].status if p in latest else "pending" for p in mine]
        out[action] = {
            "total": len(mine),
            "done": statuses.count("success"),
            "failed": statuses.count("failed"),
            "skipped": statuses.count("skipped"),
            "unknown": statuses.count("unknown"),
            "running": statuses.count("processing"),
            "waiting": statuses.count("pending"),
        }
    return out


def outcome_status(db: Session, campaign: Campaign) -> str:
    counts = progress(db, campaign) or {}
    total = sum(c["total"] for c in counts.values())
    done = sum(c["done"] for c in counts.values())
    if total and done == total:
        return S.COMPLETED
    return S.PARTIAL if done else S.FAILED


def progress_note(counts: Optional[dict]) -> str:
    names = {"like": "likes", "comment": "comments", "share": "shares"}
    return ", ".join(f"{c['done']}/{c['total']} {names[a]}" for a, c in (counts or {}).items()) or "nothing ran"


def unschedule(db: Session, campaign: Campaign, admin: User) -> None:
    if campaign.status != S.SCHEDULED:
        raise CampaignError("Only a scheduled campaign can be unscheduled")
    # back to where it was: approved if it never ran, otherwise the result so far
    has_runs = db.query(AutomationRun.id).filter(AutomationRun.campaign_id == campaign.id).first()
    back_to = outcome_status(db, campaign) if has_runs else S.USER_APPROVED
    campaign.scheduled_for = None
    campaign.retry_only = False
    campaign.waiting_reason = None
    _record(db, campaign, admin, back_to, "Unscheduled")


def request_stop(db: Session, campaign: Campaign, admin: User) -> None:
    if campaign.status != S.RUNNING:
        raise CampaignError("Only a running campaign can be stopped")
    campaign.stop_requested = True
    audit(db, admin.id, "campaign.stop_requested", "campaign", campaign.id)


def system_transition(db: Session, campaign: Campaign, to_status: str, note: Optional[str] = None) -> None:
    """Status changes made by the worker"""
    _record(db, campaign, None, to_status, note)
    _notify(db, campaign, to_status)


# ---------------- notifications ----------------

def _admin_emails(db: Session) -> List[str]:
    return [u.email for u in active_admins(db)]


def _notify(db: Session, campaign: Campaign, status: str) -> None:
    """Email + in-app notification for whoever needs to act on (or know about) this change"""
    settings = get_settings()
    name = campaign.title or f"Campaign #{campaign.id}"
    owner = campaign.user or db.get(User, campaign.user_id)
    admin_path = f"/admin/campaigns/{campaign.id}"
    user_path = f"/app/campaigns/{campaign.id}"
    admin_link = settings.app_base_url + admin_path
    user_link = settings.app_base_url + user_path
    prefix = f"[{settings.app_name}]"

    def tell_admins(kind, title, body, email_body):
        notify(db, active_admins(db), kind, title, body, admin_path, campaign.id,
               email_subject=f"{prefix} {title}", email_body=email_body, mailer=send_email)

    def tell_owner(kind, title, body, email_body):
        notify(db, [owner], kind, title, body, user_path, campaign.id,
               email_subject=f"{prefix} {title}", email_body=email_body, mailer=send_email)

    if status == S.SUBMITTED:
        tell_admins("campaign.submitted", f"New campaign request: {name}", f"From {owner.name}",
                    f"{owner.name} <{owner.email}> sent a new campaign request.\n\nPost: {campaign.post_url}\n\nPlan it here: {admin_link}")
    elif status == S.PROPOSED:
        tell_owner("campaign.proposed", f"Your plan is ready: {name}", "Review and approve it",
                   f"Hi {owner.name},\n\nThe admin prepared a plan for your campaign. Review and approve it here:\n{user_link}"
                   + (f"\n\nMessage from the admin:\n{campaign.admin_message}" if campaign.admin_message else ""))
    elif status == S.USER_APPROVED:
        tell_admins("campaign.approved", f"Plan approved: {name}", f"{owner.name} approved it. It is ready to run.",
                    f"{owner.name} approved the plan. It is ready to run.\n\n{admin_link}")
    elif status == S.CHANGES_REQUESTED:
        tell_admins("campaign.changes_requested", f"Changes requested: {name}", campaign.change_request_note,
                    f"{owner.name} asked for changes:\n\n{campaign.change_request_note}\n\n{admin_link}")
    elif status == S.CANCELLED:
        tell_admins("campaign.cancelled", f"Campaign cancelled: {name}", f"{owner.name} cancelled it",
                    f"{owner.name} cancelled the campaign.\n\n{admin_link}")
    elif status == S.REJECTED:
        tell_owner("campaign.rejected", f"Campaign request declined: {name}", campaign.reject_reason,
                   f"Hi {owner.name},\n\nYour campaign request was declined.\n\nReason: {campaign.reject_reason}\n\n{user_link}")
    elif status == S.RUNNING and not campaign.retry_only:
        tell_owner("campaign.running", f"Your campaign has started: {name}", "Follow the progress live",
                   f"Hi {owner.name},\n\nYour campaign is running now. Follow the progress here:\n{user_link}")
    elif status in FINISHED:
        label = STATUS_LABELS[status].lower()
        result = progress_note(progress(db, campaign))
        tell_owner(f"campaign.{status}", f"Campaign {label}: {name}", result,
                   f"Hi {owner.name},\n\nYour campaign is {label}: {result}.\n\n{user_link}")
        if status in (S.FAILED, S.INTERRUPTED):
            tell_admins(f"campaign.{status}", f"Campaign {label}: {name}", f"{owner.email}: {result}",
                        f"{name} ({owner.email}) is {label}: {result}.\n\n{admin_link}")


# ---------------- views ----------------

def _timeline(campaign: Campaign, viewer: User, admin_view: bool) -> list:
    out = []
    for e in campaign.events:
        if e.actor_id is None and e.to_status in RUN_STATUSES - {S.SCHEDULED}:
            by = "System"
        elif admin_view:
            by = e.actor.name if e.actor else "Deleted user"
        else:
            by = "You" if e.actor_id == viewer.id else "Admin"
        out.append({"status": e.to_status, "from_status": e.from_status, "note": e.note, "by": by, "at": e.created_at})
    return out


def user_progress(db: Session, campaign: Campaign) -> Optional[dict]:
    """The owner only sees how many actions are done out of the total"""
    counts = progress(db, campaign)
    if counts is None:
        return None
    return {a: {"done": c["done"], "total": c["total"]} for a, c in counts.items()}


def user_view(campaign: Campaign, viewer: User, db: Optional[Session] = None) -> dict:
    return {
        "id": campaign.id,
        "title": campaign.title,
        "post_url": campaign.post_url,
        "sample_comments": campaign.sample_comments or [],
        "requested_actions": campaign.requested_actions or [],
        "requested_quantity": campaign.requested_quantity,
        "user_note": campaign.user_note,
        "preferred_time": campaign.preferred_time,
        "status": campaign.status,
        "admin_message": campaign.admin_message if campaign.proposed_plan else None,
        "reject_reason": campaign.reject_reason,
        "change_request_note": campaign.change_request_note,
        "proposal": summarize(campaign.proposed_plan),
        "proposal_version": campaign.proposed_at.isoformat() if campaign.proposed_at else None,
        "timeline": _timeline(campaign, viewer, admin_view=False),
        "can_edit": campaign.status in USER_EDITABLE,
        "can_cancel": campaign.status in TRANSITIONS["cancel"][1],
        "can_respond": campaign.status == S.PROPOSED,
        "progress": user_progress(db, campaign) if db else None,
        "scheduled_for": campaign.scheduled_for if campaign.status == S.SCHEDULED else None,
        "started_at": campaign.started_at,
        "finished_at": campaign.finished_at,
        "created_at": campaign.created_at,
        "updated_at": campaign.updated_at,
    }


def owner_payload(campaign: Campaign) -> Optional[dict]:
    u = campaign.user
    return {"id": u.id, "name": u.name, "email": u.email} if u else None


def admin_view(campaign: Campaign, viewer: User, db: Optional[Session] = None) -> dict:
    plan_start = (campaign.proposed_plan or {}).get("start_at")
    return {
        "id": campaign.id,
        "user": owner_payload(campaign),
        "title": campaign.title,
        "post_url": campaign.post_url,
        "sample_comments": campaign.sample_comments or [],
        "requested_actions": campaign.requested_actions or [],
        "requested_quantity": campaign.requested_quantity,
        "user_note": campaign.user_note,
        "preferred_time": campaign.preferred_time,
        "status": campaign.status,
        "plan": campaign.plan,
        "proposed_plan": campaign.proposed_plan,
        "plan_differs_from_proposal": bool(campaign.proposed_plan) and campaign.plan != campaign.proposed_plan,
        "proposal": summarize(campaign.proposed_plan),
        "admin_message": campaign.admin_message,
        "reject_reason": campaign.reject_reason,
        "change_request_note": campaign.change_request_note,
        "timeline": _timeline(campaign, viewer, admin_view=True),
        "can_plan": campaign.status in ADMIN_PLANNABLE,
        "can_propose": campaign.status in TRANSITIONS["propose"][1],
        "can_reject": campaign.status in TRANSITIONS["reject"][1],
        "can_start": campaign.status in TRANSITIONS["start"][1],
        "can_retry": campaign.status in TRANSITIONS["retry"][1] and bool(db and retry_pairs(db, campaign)),
        "can_unschedule": campaign.status == S.SCHEDULED,
        "can_stop": campaign.status == S.RUNNING and not campaign.stop_requested,
        "planned_start": plan_start,
        "scheduled_for": campaign.scheduled_for,
        "waiting_reason": campaign.waiting_reason if campaign.status == S.SCHEDULED else None,
        "stop_requested": campaign.stop_requested,
        "retry_only": campaign.retry_only,
        "progress": progress(db, campaign) if db else None,
        "started_at": campaign.started_at,
        "finished_at": campaign.finished_at,
        "proposed_at": campaign.proposed_at,
        "approved_at": campaign.approved_at,
        "created_at": campaign.created_at,
        "updated_at": campaign.updated_at,
    }
