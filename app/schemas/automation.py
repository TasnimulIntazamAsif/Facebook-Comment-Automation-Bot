# schemas.py
from pydantic import BaseModel, Field, HttpUrl
from typing import Optional, List, Dict, Any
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
    comment_delay_min: Optional[int] = None
    comment_delay_max: Optional[int] = None


# Post actions (like / comment / share)
class ActionType(str, Enum):
    LIKE = "like"
    COMMENT = "comment"
    SHARE = "share"


class DeviceActionInput(BaseModel):
    device_ip: str
    comment_text: Optional[str] = None


class ActionBatchRequest(BaseModel):
    post_url: str = Field(..., description="Facebook post URL")
    actions: List[ActionType] = Field(..., min_length=1, description="Actions to perform (run in order like → comment → share)")
    devices: List[DeviceActionInput] = Field(..., min_length=1)
    share_text: Optional[str] = Field(None, description="Optional caption when sharing to own profile")
    action_delays: Dict[ActionType, int] = Field(default_factory=dict, description="Seconds to wait before each action on a device")
    device_delay_min: Optional[int] = Field(None, ge=0)
    device_delay_max: Optional[int] = Field(None, ge=0)
    spread_minutes: Optional[float] = Field(None, gt=0, description="Spread device starts evenly over this many minutes (overrides device delay)")
    start_at: Optional[datetime] = Field(None, description="Local time to start; omit to start now")


class ActionBatchStartResponse(BaseModel):
    message: str
    run_id: int
    total_devices: int
    total_actions: int
    status: str
    start_at: Optional[datetime] = None


class PostActionResponse(BaseModel):
    id: int
    run_id: Optional[int] = None
    device_id: int
    device_ip: Optional[str] = None
    action_type: str
    text: Optional[str] = None
    post_url: str
    status: str
    error_message: Optional[str] = None
    executed_at: Optional[datetime] = None
    created_at: datetime


class DeviceGroup(BaseModel):
    """A name for the phones in one IP range"""
    name: str = Field(..., max_length=40)
    range: str = Field(..., max_length=50, description="192.168.2.0/24, 192.168.2.x or 192.168.2.10-50")


class DeviceInfo(BaseModel):
    group: Optional[str] = None
    label: str


# Config device list update
class DeviceListUpdate(BaseModel):
    devices: List[str]
    device_groups: Optional[List[DeviceGroup]] = Field(None, max_length=100, description="Leave out to keep the saved groups")


class DeviceListUpdateResponse(BaseModel):
    devices: List[str]
    device_groups: List[DeviceGroup] = []
    device_info: Dict[str, DeviceInfo] = {}


# App config
class AppConfig(BaseModel):
    devices: List[str] = []
    device_groups: List[DeviceGroup] = []
    device_info: Dict[str, DeviceInfo] = {}  # serial -> group and display name
    facebook_package: Optional[str] = None
    default_post_url: Optional[str] = None
    app_launch_wait: Optional[int] = None
    page_load_wait: Optional[int] = None
    click_delay: Optional[float] = None
    wait_after_like: Optional[int] = None
    log_file: Optional[str] = None
    max_retries: Optional[int] = None
    retry_backoff: Optional[float] = None


# ADB
class AdbDevice(BaseModel):
    serial: str
    ip: str
    state: str


class AdbDevicesResponse(BaseModel):
    devices: List[AdbDevice]
    error: Optional[str] = None


class AdbConnectDevice(BaseModel):
    serial: str
    connected: bool


class AdbConnectResponse(BaseModel):
    devices: List[AdbConnectDevice]


class FbLoginDevice(BaseModel):
    serial: str
    state: str  # ok | logged_out | unknown | error
    activity: Optional[str] = None


class FbLoginResponse(BaseModel):
    devices: List[FbLoginDevice]


class KeyboardDevice(BaseModel):
    serial: str
    installed: bool
    error: Optional[str] = None


class KeyboardStatusResponse(BaseModel):
    devices: List[KeyboardDevice]


class KeyboardInstallRequest(BaseModel):
    devices: List[str] = Field(..., min_length=1)


class DeviceStatusResponse(BaseModel):
    device_id: int
    device_ip: str
    is_ready: bool
    status: str
    last_active: Optional[datetime] = None


# Generic message responses
class MessageResponse(BaseModel):
    message: str


class RetryResponse(BaseModel):
    message: str
    comment_id: int


class DeleteDeviceResponse(BaseModel):
    message: str


class StopAutomationResponse(BaseModel):
    message: str


# Health
class HealthResponse(BaseModel):
    status: str
    database: str
    timestamp: str


# Automation runs
class AutomationRunResponse(BaseModel):
    id: int
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    total_comments: int
    successful_comments: int
    failed_comments: int
    status: str


class BatchCommentResponse(BaseModel):
    total: int
    successful: int
    failed: int
    results: List[CommentResponse]


class BatchStartResponse(BaseModel):
    message: str
    total_comments: int
    status: str


# Automation Control
class AutomationStatus(BaseModel):
    is_running: bool
    current_run_id: Optional[int] = None
    total_comments: int
    successful_comments: int
    failed_comments: int
    start_time: Optional[datetime] = None
    devices_active: int
    state: str = "idle"  # idle, scheduled, running, stopping
    scheduled_start: Optional[datetime] = None


class AutomationStartResponse(BaseModel):
    message: str
    run_id: int
    status: str