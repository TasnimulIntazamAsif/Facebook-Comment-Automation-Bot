# app/models/__init__.py - import every model so Base.metadata (and Alembic) sees them
from app.database import Base
from app.models.automation import Device, Comment, CommentLog, PostAction, AutomationRun, WorkerStatus
from app.models.user import User, UserRole, UserStatus, AuditLog, RefreshToken, PasswordResetToken
from app.models.campaign import Campaign, CampaignEvent, CampaignStatus
from app.models.notification import Notification
from app.models.setting import AppSetting

__all__ = [
    "Base",
    "Device", "Comment", "CommentLog", "PostAction", "AutomationRun", "WorkerStatus",
    "User", "UserRole", "UserStatus", "AuditLog", "RefreshToken", "PasswordResetToken",
    "Campaign", "CampaignEvent", "CampaignStatus", "Notification", "AppSetting",
]
