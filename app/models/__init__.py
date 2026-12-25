# app/models/__init__.py - import every model so Base.metadata (and Alembic) sees them
from app.database import Base
from app.models.automation import Device, Comment, CommentLog, PostAction, AutomationRun
from app.models.user import User, UserRole, UserStatus, AuditLog, RefreshToken, PasswordResetToken
from app.models.campaign import Campaign, CampaignEvent, CampaignStatus

__all__ = [
    "Base",
    "Device", "Comment", "CommentLog", "PostAction", "AutomationRun",
    "User", "UserRole", "UserStatus", "AuditLog", "RefreshToken", "PasswordResetToken",
    "Campaign", "CampaignEvent", "CampaignStatus",
]
