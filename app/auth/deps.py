# app/auth/deps.py
"""FastAPI dependencies that decide who may call an endpoint"""
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.tokens import ACCESS_COOKIE, decode_access_token
from app.database import get_db
from app.models import User, UserStatus


def _token_from_request(request: Request) -> Optional[str]:
    token = request.cookies.get(ACCESS_COOKIE)
    if token:
        return token
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    token = _token_from_request(request)
    user_id = decode_access_token(token) if token else None
    if user_id is None:
        return None
    user = db.get(User, user_id)
    # Rejected / suspended accounts lose access immediately, even with a valid token
    if not user or user.status in (UserStatus.REJECTED, UserStatus.SUSPENDED):
        return None
    return user


def get_current_user(user: Optional[User] = Depends(get_optional_user)) -> User:
    """Any logged-in account, including one still waiting for approval"""
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not logged in")
    return user


def require_active_user(user: User = Depends(get_current_user)) -> User:
    """A logged-in account that the admin has approved"""
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is waiting for admin approval")
    return user


def require_admin(user: User = Depends(require_active_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin only")
    return user
