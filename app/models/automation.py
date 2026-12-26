# app/models/automation.py
from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship
from app.database import Base


class Device(Base):
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    device_ip = Column(String(50), unique=True, nullable=False, index=True)
    device_name = Column(String(100))
    status = Column(String(20), default='active')
    last_active = Column(DateTime, nullable=True)
    # A device works on one run at a time (campaign or manual). The lock is
    # released when the run ends, or treated as stale once its heartbeat stops.
    locked_by_run_id = Column(Integer, ForeignKey("automation_runs.id", ondelete="SET NULL"), nullable=True, index=True)
    locked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    comments = relationship("Comment", back_populates="device")
    logs = relationship("CommentLog", back_populates="device")


class Comment(Base):
    __tablename__ = "comments"

    id = Column(Integer, primary_key=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    comment_text = Column(Text, nullable=False)
    post_url = Column(Text, nullable=False)
    status = Column(String(20), default='pending')  # pending, processing, success, failed
    attempt_count = Column(Integer, default=0)
    error_message = Column(Text, nullable=True)
    posted_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    device = relationship("Device", back_populates="comments")
    logs = relationship("CommentLog", back_populates="comment")


class CommentLog(Base):
    __tablename__ = "comment_logs"

    id = Column(Integer, primary_key=True, index=True)
    comment_id = Column(Integer, ForeignKey("comments.id"), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    status = Column(String(20))
    error_message = Column(Text, nullable=True)
    response_time = Column(Integer, nullable=True)  # in milliseconds
    created_at = Column(DateTime, server_default=func.now())

    comment = relationship("Comment", back_populates="logs")
    device = relationship("Device", back_populates="logs")


class PostAction(Base):
    """One like / comment / share performed by one device on one post"""
    __tablename__ = "post_actions"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(Integer, ForeignKey("automation_runs.id"), nullable=True, index=True)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    action_type = Column(String(20), nullable=False)  # like, comment, share
    text = Column(Text, nullable=True)  # comment text or share caption
    post_url = Column(Text, nullable=False)
    # pending, processing, success, failed, skipped, unknown (interrupted mid-action: check the phone)
    status = Column(String(20), default='pending')
    error_message = Column(Text, nullable=True)
    executed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    device = relationship("Device")


class AutomationRun(Base):
    __tablename__ = "automation_runs"

    id = Column(Integer, primary_key=True, index=True)
    start_time = Column(DateTime, server_default=func.now())
    end_time = Column(DateTime, nullable=True)
    total_comments = Column(Integer, default=0)
    successful_comments = Column(Integer, default=0)
    failed_comments = Column(Integer, default=0)
    status = Column(String(20), default='running')  # scheduled, running, completed, stopped, failed, interrupted
    kind = Column(String(20), nullable=False, server_default="manual")  # manual (Automation page) or campaign
    campaign_id = Column(Integer, ForeignKey("campaigns.id", ondelete="SET NULL"), nullable=True, index=True)
    heartbeat_at = Column(DateTime, nullable=True)  # updated while the run's process is alive


class WorkerStatus(Base):
    """One row per worker process: lets the admin see whether the worker is running"""
    __tablename__ = "worker_status"

    id = Column(Integer, primary_key=True)
    hostname = Column(String(255), nullable=False)
    pid = Column(Integer, nullable=False)
    started_at = Column(DateTime, nullable=False)
    heartbeat_at = Column(DateTime, nullable=False)