# app/models/campaign.py
from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class CampaignStatus:
    SUBMITTED = "submitted"                  # user sent the request
    PROPOSED = "proposed"                    # admin sent a plan, waiting for the user
    CHANGES_REQUESTED = "changes_requested"  # user asked the admin to change the plan
    USER_APPROVED = "user_approved"          # user approved, admin can run it
    REJECTED = "rejected"                    # admin declined the request
    CANCELLED = "cancelled"                  # user withdrew the request
    SCHEDULED = "scheduled"                  # admin started it; the worker picks it up when due
    RUNNING = "running"                      # the worker is running it on the devices
    COMPLETED = "completed"                  # every action succeeded
    PARTIAL = "partial"                      # finished, some actions failed or were skipped
    FAILED = "failed"                        # finished, nothing succeeded
    STOPPED = "stopped"                      # admin stopped it
    INTERRUPTED = "interrupted"              # the worker died mid-run


class Campaign(Base):
    __tablename__ = "campaigns"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)

    # What the user asked for
    title = Column(String(150), nullable=True)
    post_url = Column(Text, nullable=False)
    sample_comments = Column(JSON, nullable=False, default=list)    # list[str]
    requested_actions = Column(JSON, nullable=False, default=list)  # subset of like/comment/share
    requested_quantity = Column(Integer, nullable=True)             # roughly how many accounts
    user_note = Column(Text, nullable=True)
    preferred_time = Column(DateTime, nullable=True)

    status = Column(String(30), nullable=False, default=CampaignStatus.SUBMITTED, index=True)

    # Admin side: `plan` is the admin's working draft; `proposed_plan` is the
    # snapshot the user reviews/approves (and what will be run).
    plan = Column(JSON, nullable=True)
    proposed_plan = Column(JSON, nullable=True)
    admin_message = Column(Text, nullable=True)  # feedback sent with the proposal
    reject_reason = Column(Text, nullable=True)
    change_request_note = Column(Text, nullable=True)  # latest "request changes" note from the user

    proposed_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)

    # Running
    scheduled_for = Column(DateTime, nullable=True)       # None = as soon as the worker sees it
    retry_only = Column(Boolean, nullable=False, server_default="false")  # next run: only failed/skipped actions
    stop_requested = Column(Boolean, nullable=False, server_default="false")
    waiting_reason = Column(Text, nullable=True)          # why a scheduled run hasn't started (busy devices ...)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    user = relationship("User")
    events = relationship("CampaignEvent", back_populates="campaign", order_by="CampaignEvent.id",
                          cascade="all, delete-orphan", passive_deletes=True)


class CampaignEvent(Base):
    """Timeline: every status change with who did it and an optional note"""
    __tablename__ = "campaign_events"

    id = Column(Integer, primary_key=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    from_status = Column(String(30), nullable=True)
    to_status = Column(String(30), nullable=False)
    note = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)

    campaign = relationship("Campaign", back_populates="events")
    actor = relationship("User")
