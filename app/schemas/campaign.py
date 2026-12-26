# app/schemas/campaign.py
"""
User-facing and admin-facing campaign schemas are deliberately separate:
user responses never contain device ids, serials or IPs.
"""
from datetime import datetime
from typing import Dict, List, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.automation import ActionType

FACEBOOK_HOSTS = ("facebook.com", "fb.com", "fb.watch", "fb.me")


def validate_post_url(url: str) -> str:
    url = url.strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not any(host == h or host.endswith("." + h) for h in FACEBOOK_HOSTS):
        raise ValueError("Enter a Facebook post link (facebook.com, fb.watch ...)")
    return url


def clean_comments(comments: List[str]) -> List[str]:
    cleaned = [c.strip() for c in comments if c and c.strip()]
    if not cleaned:
        raise ValueError("Add at least one sample comment")
    if any(len(c) > 1000 for c in cleaned):
        raise ValueError("Each comment can be at most 1000 characters")
    return cleaned


# ---------- User side ----------

class CampaignCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=150)
    post_url: str
    sample_comments: List[str] = Field(default_factory=list, max_length=50)
    requested_actions: List[ActionType] = Field(..., min_length=1)
    requested_quantity: Optional[int] = Field(None, ge=1, le=10000)
    user_note: Optional[str] = Field(None, max_length=2000)
    preferred_time: Optional[datetime] = None

    @field_validator("post_url")
    @classmethod
    def check_url(cls, v):
        return validate_post_url(v)

    @field_validator("requested_actions")
    @classmethod
    def unique_actions(cls, v):
        return list(dict.fromkeys(v))

    @model_validator(mode="after")
    def comments_when_commenting(self):
        self.sample_comments = [c.strip() for c in self.sample_comments if c and c.strip()]
        if ActionType.COMMENT in self.requested_actions:
            self.sample_comments = clean_comments(self.sample_comments)
        elif any(len(c) > 1000 for c in self.sample_comments):
            raise ValueError("Each comment can be at most 1000 characters")
        return self


class CampaignUpdate(CampaignCreate):
    """The user edits their request (only while it is submitted / changes requested)"""


class ApproveRequest(BaseModel):
    version: Optional[str] = Field(None, description="proposal_version the user reviewed")


class ChangeRequest(BaseModel):
    note: str = Field(..., min_length=1, max_length=2000)


class TimelineEntry(BaseModel):
    status: str
    from_status: Optional[str] = None
    note: Optional[str] = None
    by: str  # "You", "Admin", or the admin's name on the admin side
    at: datetime


class ProposalSummary(BaseModel):
    """What the user sees of the admin's plan: counts, texts and timing only"""
    likes: int
    comments: int
    shares: int
    comment_texts: List[str]
    share_text: Optional[str] = None
    start_at: Optional[datetime] = None
    spread_minutes: Optional[float] = None
    gap_seconds_min: Optional[int] = None
    gap_seconds_max: Optional[int] = None
    estimated_minutes: Optional[float] = None


class ActionProgressUser(BaseModel):
    done: int
    total: int


class ActionProgress(ActionProgressUser):
    failed: int
    skipped: int
    unknown: int
    running: int
    waiting: int


class StartRequest(BaseModel):
    when: str = Field("now", pattern="^(now|planned)$", description="now, or at the plan's start time")


class RetryRequest(StartRequest):
    devices: Optional[List[str]] = Field(None, max_length=500,
                                         description="Devices to retry on, one per failed device. Empty = the same devices")


class MessageRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)


class LatestMessage(BaseModel):
    text: str
    at: datetime


class CampaignUserView(BaseModel):
    id: int
    title: Optional[str] = None
    post_url: str
    sample_comments: List[str]
    requested_actions: List[str]
    requested_quantity: Optional[int] = None
    user_note: Optional[str] = None
    preferred_time: Optional[datetime] = None
    status: str
    admin_message: Optional[str] = None
    reject_reason: Optional[str] = None
    change_request_note: Optional[str] = None
    proposal: Optional[ProposalSummary] = None
    proposal_version: Optional[str] = None  # send back with approve
    timeline: List[TimelineEntry] = []
    can_edit: bool
    can_cancel: bool
    can_respond: bool  # approve / request changes
    can_delete: bool
    latest_message: Optional[LatestMessage] = None  # from the admin, until the campaign moves on
    progress: Optional[Dict[str, ActionProgressUser]] = None
    scheduled_for: Optional[datetime] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CampaignUserListItem(BaseModel):
    can_delete: bool
    id: int
    title: Optional[str] = None
    post_url: str
    status: str
    requested_actions: List[str]
    created_at: datetime
    updated_at: datetime


# ---------- Admin side ----------

class PlanDevice(BaseModel):
    device_ip: str = Field(..., min_length=3, max_length=50)
    comment: Optional[str] = Field(None, max_length=1000)
    # Only set when a retry moved some actions to another device; None = every action in the plan
    actions: Optional[List[ActionType]] = None


class CampaignPlan(BaseModel):
    actions: List[ActionType] = Field(default_factory=list)
    devices: List[PlanDevice] = Field(default_factory=list, max_length=500)
    share_text: Optional[str] = Field(None, max_length=1000)
    action_delays: Dict[ActionType, int] = Field(default_factory=dict)
    device_delay_min: Optional[int] = Field(None, ge=0, le=86400)
    device_delay_max: Optional[int] = Field(None, ge=0, le=86400)
    spread_minutes: Optional[float] = Field(None, gt=0, le=10080)
    start_at: Optional[datetime] = None

    @field_validator("actions")
    @classmethod
    def unique_actions(cls, v):
        return list(dict.fromkeys(v))

    @field_validator("action_delays")
    @classmethod
    def non_negative_delays(cls, v):
        if any(d < 0 or d > 86400 for d in v.values()):
            raise ValueError("Delays must be between 0 and 86400 seconds")
        return v


class ProposeRequest(BaseModel):
    message: Optional[str] = Field(None, max_length=2000)


class RejectRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=2000)


class CampaignOwner(BaseModel):
    id: int
    name: str
    email: str


class CampaignAdminView(BaseModel):
    id: int
    user: Optional[CampaignOwner] = None
    title: Optional[str] = None
    post_url: str
    sample_comments: List[str]
    requested_actions: List[str]
    requested_quantity: Optional[int] = None
    user_note: Optional[str] = None
    preferred_time: Optional[datetime] = None
    status: str
    plan: Optional[CampaignPlan] = None
    proposed_plan: Optional[CampaignPlan] = None
    plan_differs_from_proposal: bool
    proposal: Optional[ProposalSummary] = None
    admin_message: Optional[str] = None
    reject_reason: Optional[str] = None
    change_request_note: Optional[str] = None
    timeline: List[TimelineEntry] = []
    can_plan: bool
    can_propose: bool
    can_reject: bool
    can_start: bool
    can_retry: bool
    can_unschedule: bool
    can_stop: bool
    planned_start: Optional[datetime] = None
    scheduled_for: Optional[datetime] = None
    waiting_reason: Optional[str] = None
    stop_requested: bool = False
    retry_only: bool = False
    progress: Optional[Dict[str, ActionProgress]] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    proposed_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class CampaignAdminListItem(BaseModel):
    id: int
    user: Optional[CampaignOwner] = None
    title: Optional[str] = None
    post_url: str
    status: str
    requested_actions: List[str]
    requested_quantity: Optional[int] = None
    created_at: datetime
    updated_at: datetime


class CampaignAdminList(BaseModel):
    campaigns: List[CampaignAdminListItem]
    counts: Dict[str, int]
    needs_attention: int
    worker: Optional[dict] = None


class ResultRow(BaseModel):
    device_ip: str
    action: str
    status: str  # success, failed, skipped, unknown, processing, pending (not run yet)
    error: Optional[str] = None
    executed_at: Optional[datetime] = None
    run_id: Optional[int] = None


class RunSummary(BaseModel):
    id: int
    status: str
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    actions: int


class RetryJob(BaseModel):
    """What one device still has to do"""
    device_ip: str
    actions: List[str]
    comment: Optional[str] = None
    error: Optional[str] = None


class RetryDevice(BaseModel):
    device_ip: str
    available: bool  # False: it already did these actions on this post


class RetryOptions(BaseModel):
    jobs: List[RetryJob]
    devices: List[RetryDevice]


class CampaignResults(BaseModel):
    rows: List[ResultRow]
    runs: List[RunSummary]
    busy_devices: Dict[str, dict]
