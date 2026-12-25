# app/schemas/auth.py
from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, EmailStr, Field


class SignupRequest(BaseModel):
    email: EmailStr
    name: str = Field(..., min_length=1, max_length=150)
    password: str = Field(..., max_length=200)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., max_length=200)


class GoogleLoginRequest(BaseModel):
    credential: str = Field(..., description="ID token from the Google Sign-In button")


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    token: str
    password: str = Field(..., max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: Optional[str] = Field(None, description="Not needed if the account has no password yet (Google only)")
    new_password: str = Field(..., max_length=200)


class UpdateProfileRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=150)


class MeResponse(BaseModel):
    id: int
    email: str
    name: str
    role: str
    status: str
    status_reason: Optional[str] = None
    has_password: bool
    google_linked: bool


class AuthConfigResponse(BaseModel):
    google_client_id: Optional[str] = None
    email_enabled: bool


# ---- Admin user management ----

class AdminUserResponse(BaseModel):
    id: int
    email: str
    name: str
    role: str
    status: str
    status_reason: Optional[str] = None
    google_linked: bool
    has_password: bool
    approved_at: Optional[datetime] = None
    last_login_at: Optional[datetime] = None
    created_at: datetime


class AdminCreateUserRequest(BaseModel):
    email: EmailStr
    name: str = Field(..., min_length=1, max_length=150)
    password: str = Field(..., max_length=200)
    role: str = Field("user", pattern="^(user|admin)$")


class AdminUpdateUserRequest(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=150)
    role: Optional[str] = Field(None, pattern="^(user|admin)$")


class ReasonRequest(BaseModel):
    reason: Optional[str] = Field(None, max_length=500)


class AdminSetPasswordRequest(BaseModel):
    password: str = Field(..., max_length=200)


class AdminUserCounts(BaseModel):
    pending: int
    active: int
    rejected: int
    suspended: int
    total: int


class AdminUserListResponse(BaseModel):
    users: List[AdminUserResponse]
    counts: AdminUserCounts


class OkResponse(BaseModel):
    ok: bool = True
    message: Optional[str] = None
