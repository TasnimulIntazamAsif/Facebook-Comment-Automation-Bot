# schemas.py
from pydantic import BaseModel, Field, HttpUrl
from typing import Optional, List, Dict
from datetime import datetime
from enum import Enum


class DeviceStatus(str, Enum):
    ACTIVE = "active"
    INACTIVE = "inactive"
    BUSY = "busy"
    ERROR = "error"


class CommentStatus(str, Enum):
    PENDING = "pending"
    PROCESSING = "processing"
    SUCCESS = "success"
    FAILED = "failed"


# Device Schemas
class DeviceBase(BaseModel):
    device_ip: str
    device_name: Optional[str] = None
    status: DeviceStatus = DeviceStatus.ACTIVE


class DeviceCreate(DeviceBase):
    pass


class DeviceResponse(DeviceBase):
    id: int
    last_active: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Comment Schemas
class CommentBase(BaseModel):
    comment_text: str
    post_url: str


class CommentCreate(CommentBase):
    device_id: int


class CommentUpdate(BaseModel):
    status: Optional[CommentStatus] = None
    error_message: Optional[str] = None
    posted_at: Optional[datetime] = None


class CommentResponse(CommentBase):
    id: int
    device_id: int
    status: CommentStatus
    attempt_count: int
    error_message: Optional[str] = None
    posted_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


# Batch Comment Request
class BatchCommentRequest(BaseModel):
    comments: Dict[str, str] = Field(..., description="Device IP to comment mapping")
    post_url: str = Field(..., description="Facebook post URL")
    device_filter: Optional[str] = None


class BatchCommentResponse(BaseModel):
    total: int
    successful: int
    failed: int
    results: List[CommentResponse]


# Automation Control
class AutomationStatus(BaseModel):
    is_running: bool
    current_run_id: Optional[int] = None
    total_comments: int
    successful_comments: int
    failed_comments: int
    start_time: Optional[datetime] = None
    devices_active: int


class AutomationStartResponse(BaseModel):
    message: str
    run_id: int
    status: str