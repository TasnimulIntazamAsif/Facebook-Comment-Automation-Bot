# app/routers/auth.py
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user
from app.auth.google import verify_google_token
from app.auth.passwords import verify_password
from app.auth.tokens import (
    REFRESH_COOKIE, clear_auth_cookies, create_access_token, create_refresh_token,
    find_refresh_token, set_auth_cookies, utcnow,
)
from app.config import get_settings
from app.database import get_db
from app.limiter import limiter
from app.models import User, UserStatus
from app.schemas.auth import (
    AuthConfigResponse, ChangePasswordRequest, ForgotPasswordRequest, GoogleLoginRequest,
    LoginRequest, MeResponse, OkResponse, ResetPasswordRequest, SignupRequest, UpdateProfileRequest,
)
from app.services.audit import audit
from app.services.email import email_enabled
from app.services import users as users_service
from app.services import google_signin

router = APIRouter(prefix="/auth", tags=["Auth"])

BLOCKED_MESSAGES = {
    UserStatus.REJECTED: "Your account request was rejected",
    UserStatus.SUSPENDED: "Your account is suspended",
}


def me_payload(user: User) -> dict:
    return {
        "id": user.id, "email": user.email, "name": user.name, "role": user.role,
        "status": user.status, "status_reason": user.status_reason,
        "has_password": bool(user.password_hash), "google_linked": bool(user.google_sub),
    }


def ensure_not_blocked(user: User) -> None:
    if user.status in BLOCKED_MESSAGES:
        msg = BLOCKED_MESSAGES[user.status]
        if user.status_reason:
            msg += f": {user.status_reason}"
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)


def start_session(db: Session, request: Request, response: Response, user: User, how: str) -> dict:
    """Issue cookies for a user who just proved who they are"""
    ensure_not_blocked(user)
    user.last_login_at = datetime.now()
    refresh = create_refresh_token(db, user, request.headers.get("user-agent"))
    audit(db, user.id, f"auth.login.{how}", "user", user.id)
    db.commit()
    set_auth_cookies(response, create_access_token(user), refresh)
    return me_payload(user)


@router.get("/config", response_model=AuthConfigResponse)
def auth_config(db: Session = Depends(get_db)):
    """Public settings the login page needs"""
    return {"google_client_id": google_signin.client_id(db), "email_enabled": email_enabled()}


@router.post("/signup", response_model=MeResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")
def signup(request: Request, response: Response, payload: SignupRequest, db: Session = Depends(get_db)):
    """Create an account. It stays 'pending' until an admin approves it."""
    try:
        user = users_service.create_user(db, payload.email, payload.name, payload.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    users_service.notify_admins_of_signup(db, user)
    return start_session(db, request, response, user, "signup")


@router.post("/login", response_model=MeResponse)
@limiter.limit("10/minute")
def login(request: Request, response: Response, payload: LoginRequest, db: Session = Depends(get_db)):
    user = users_service.get_user_by_email(db, payload.email)
    if not user or not verify_password(payload.password, user.password_hash):
        if user and not user.password_hash and user.google_sub:
            raise HTTPException(status_code=401, detail="This account uses Google Sign-In")
        raise HTTPException(status_code=401, detail="Wrong email or password")
    return start_session(db, request, response, user, "password")


@router.post("/google", response_model=MeResponse)
@limiter.limit("10/minute")
def google_login(request: Request, response: Response, payload: GoogleLoginRequest, db: Session = Depends(get_db)):
    """Log in or sign up with the ID token from the Google Sign-In button"""
    try:
        identity = verify_google_token(payload.credential, google_signin.client_id(db))
        user, created = users_service.find_or_create_google_user(db, identity)
    except ValueError as e:
        raise HTTPException(status_code=401, detail=str(e))
    if created:
        users_service.notify_admins_of_signup(db, user)
    return start_session(db, request, response, user, "google")


@router.post("/refresh", response_model=MeResponse)
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    """Swap the refresh cookie for a new access cookie"""
    row = find_refresh_token(db, request.cookies.get(REFRESH_COOKIE, ""))
    user = db.get(User, row.user_id) if row else None
    if not user or user.status in BLOCKED_MESSAGES:
        clear_auth_cookies(response)
        raise HTTPException(status_code=401, detail="Session expired, please log in again")
    set_auth_cookies(response, create_access_token(user))
    return me_payload(user)


@router.post("/logout", response_model=OkResponse)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    row = find_refresh_token(db, request.cookies.get(REFRESH_COOKIE, ""))
    if row:
        row.revoked_at = utcnow()
        db.commit()
    clear_auth_cookies(response)
    return {"ok": True}


@router.get("/me", response_model=MeResponse)
def me(user: User = Depends(get_current_user)):
    return me_payload(user)


@router.patch("/me", response_model=MeResponse)
def update_me(payload: UpdateProfileRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    user.name = payload.name.strip()
    db.commit()
    return me_payload(user)


@router.post("/change-password", response_model=OkResponse)
@limiter.limit("5/minute")
def change_password(request: Request, response: Response, payload: ChangePasswordRequest,
                    user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    if user.password_hash and not verify_password(payload.current_password or "", user.password_hash):
        raise HTTPException(status_code=400, detail="Current password is wrong")
    try:
        users_service.set_password(db, user, payload.new_password, user.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    # Other sessions were logged out; keep this one
    refresh_token = create_refresh_token(db, user, request.headers.get("user-agent"))
    db.commit()
    set_auth_cookies(response, create_access_token(user), refresh_token)
    return {"ok": True, "message": "Password changed"}


@router.post("/forgot-password", response_model=OkResponse)
@limiter.limit("3/minute")
def forgot_password(request: Request, payload: ForgotPasswordRequest, db: Session = Depends(get_db)):
    """Always answers the same, so it can't be used to find out which emails have accounts"""
    users_service.start_password_reset(db, payload.email)
    db.commit()
    return {"ok": True, "message": "If an account exists for this email, a reset link has been sent"}


@router.post("/reset-password", response_model=OkResponse)
@limiter.limit("5/minute")
def reset_password(request: Request, payload: ResetPasswordRequest, db: Session = Depends(get_db)):
    try:
        users_service.finish_password_reset(db, payload.token, payload.password)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    return {"ok": True, "message": "Password changed, please log in"}
