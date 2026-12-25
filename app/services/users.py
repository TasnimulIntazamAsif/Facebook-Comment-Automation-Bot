# app/services/users.py
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.auth.passwords import hash_password, password_problem
from app.config import get_settings
from app.models import User, UserRole, UserStatus
from app.services.audit import audit

logger = logging.getLogger(__name__)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def get_user_by_email(db: Session, email: str) -> Optional[User]:
    return db.query(User).filter(User.email == normalize_email(email)).first()


def create_user(db: Session, email: str, name: str, password: Optional[str] = None,
                role: str = UserRole.USER, status: str = UserStatus.PENDING,
                google_sub: Optional[str] = None, created_by: Optional[int] = None) -> User:
    """Create a user (caller commits). Raises ValueError on bad input."""
    email = normalize_email(email)
    if get_user_by_email(db, email):
        raise ValueError("An account with this email already exists")
    if password is not None:
        problem = password_problem(password)
        if problem:
            raise ValueError(problem)
    user = User(
        email=email,
        name=name.strip() or email.split("@")[0],
        password_hash=hash_password(password) if password else None,
        google_sub=google_sub,
        role=role,
        status=status,
    )
    if status == UserStatus.ACTIVE:
        user.approved_by = created_by
        user.approved_at = datetime.now()
    db.add(user)
    db.flush()
    audit(db, created_by, "user.create", "user", user.id, f"{email} role={role} status={status}")
    return user


def ensure_first_admin(db: Session) -> None:
    """Create the first admin from ADMIN_EMAIL / ADMIN_PASSWORD if no admin exists yet"""
    if db.query(User).filter(User.role == UserRole.ADMIN).first():
        return
    settings = get_settings()
    if not settings.admin_email or not settings.admin_password:
        logger.warning("No admin account exists. Set ADMIN_EMAIL and ADMIN_PASSWORD in .env "
                       "or run: python -m app.cli create-admin")
        return
    try:
        create_user(db, settings.admin_email, settings.admin_name, settings.admin_password,
                    role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        db.commit()
        logger.info(f"Created first admin account: {settings.admin_email}")
    except ValueError as e:
        db.rollback()
        logger.error(f"Could not create first admin ({settings.admin_email}): {e}")
