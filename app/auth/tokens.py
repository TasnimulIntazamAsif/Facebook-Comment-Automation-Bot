# app/auth/tokens.py
"""
Two cookies:
  access_token  - short-lived JWT (user id + role), sent with every request
  refresh_token - random opaque token, stored hashed in refresh_tokens, used
                  only by /auth/refresh to issue a new access token
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import jwt
from fastapi import Response
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import RefreshToken, User

ACCESS_COOKIE = "access_token"
REFRESH_COOKIE = "refresh_token"
REFRESH_COOKIE_PATH = "/auth"
JWT_ALGORITHM = "HS256"


def utcnow() -> datetime:
    """Naive UTC datetime (DB columns are timezone-less)"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def sha256(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_access_token(user: User) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "role": user.role,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> Optional[int]:
    """Return the user id from a valid access token, else None"""
    try:
        payload = jwt.decode(token, get_settings().jwt_secret, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError:
        return None
    if payload.get("type") != "access":
        return None
    try:
        return int(payload["sub"])
    except (KeyError, ValueError):
        return None


def create_refresh_token(db: Session, user: User, user_agent: Optional[str] = None) -> str:
    token = secrets.token_urlsafe(48)
    db.add(RefreshToken(
        user_id=user.id,
        token_hash=sha256(token),
        expires_at=utcnow() + timedelta(days=get_settings().refresh_token_days),
        user_agent=(user_agent or "")[:255] or None,
    ))
    return token


def find_refresh_token(db: Session, token: str) -> Optional[RefreshToken]:
    """A refresh token that exists, is not revoked and not expired"""
    if not token:
        return None
    row = db.query(RefreshToken).filter(RefreshToken.token_hash == sha256(token)).first()
    if not row or row.revoked_at or row.expires_at < utcnow():
        return None
    return row


def revoke_user_sessions(db: Session, user_id: int) -> None:
    """Log the user out everywhere (e.g. after suspend or password change)"""
    db.query(RefreshToken).filter(
        RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)
    ).update({RefreshToken.revoked_at: utcnow()}, synchronize_session=False)


def set_auth_cookies(response: Response, access_token: str, refresh_token: Optional[str] = None) -> None:
    settings = get_settings()
    response.set_cookie(
        ACCESS_COOKIE, access_token, httponly=True, secure=settings.cookie_secure, samesite="lax",
        max_age=settings.access_token_minutes * 60, path="/",
    )
    if refresh_token:
        response.set_cookie(
            REFRESH_COOKIE, refresh_token, httponly=True, secure=settings.cookie_secure, samesite="lax",
            max_age=settings.refresh_token_days * 86400, path=REFRESH_COOKIE_PATH,
        )


def clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path=REFRESH_COOKIE_PATH)
