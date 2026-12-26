# app/services/users.py
import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional, Tuple

from sqlalchemy.orm import Session

from app.auth.google import GoogleIdentity
from app.auth.passwords import hash_password, password_problem
from app.auth.tokens import revoke_user_sessions, sha256, utcnow
from app.config import get_settings
from app.models import AuditLog, PasswordResetToken, User, UserRole, UserStatus
from app.services.audit import audit
from app.services.email import email_enabled, send_email
from app.services.notifications import active_admins, notify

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


def notify_admins_of_signup(db: Session, user: User) -> None:
    settings = get_settings()
    notify(db, active_admins(db), "user.signup", f"New account waiting for approval: {user.name}", user.email,
           "/admin/users?status=pending",
           email_subject=f"[{settings.app_name}] New account waiting for approval",
           email_body=f"{user.name} <{user.email}> signed up and is waiting for approval.\n\n"
                      f"Review it here: {settings.app_base_url}/admin/users?status=pending",
           mailer=send_email)


def find_or_create_google_user(db: Session, identity: GoogleIdentity) -> Tuple[User, bool]:
    """
    Match by Google id, then by verified email (links Google to that account),
    else create a new pending account. Returns (user, created).
    """
    user = db.query(User).filter(User.google_sub == identity.sub).first()
    if user:
        return user, False
    if not identity.email or not identity.email_verified:
        raise ValueError("Google account email is not verified")
    user = get_user_by_email(db, identity.email)
    if user:
        user.google_sub = identity.sub
        audit(db, user.id, "user.link_google", "user", user.id)
        return user, False
    return create_user(db, identity.email, identity.name, password=None, google_sub=identity.sub), True


# ---- Admin actions on accounts ----

def approve_user(db: Session, user: User, admin: User) -> None:
    user.status = UserStatus.ACTIVE
    user.status_reason = None
    user.approved_by = admin.id
    user.approved_at = datetime.now()
    audit(db, admin.id, "user.approve", "user", user.id, user.email)
    settings = get_settings()
    notify(db, [user], "user.approved", "Welcome! Your account is approved",
           "You can send campaign requests now.", "/app",
           email_subject=f"[{settings.app_name}] Your account is approved",
           email_body=f"Hi {user.name},\n\nYour account has been approved. Log in here: {settings.app_base_url}/login",
           mailer=send_email)


def reject_user(db: Session, user: User, admin: User, reason: Optional[str]) -> None:
    user.status = UserStatus.REJECTED
    user.status_reason = reason
    revoke_user_sessions(db, user.id)
    audit(db, admin.id, "user.reject", "user", user.id, reason)


def suspend_user(db: Session, user: User, admin: User, reason: Optional[str]) -> None:
    user.status = UserStatus.SUSPENDED
    user.status_reason = reason
    revoke_user_sessions(db, user.id)
    audit(db, admin.id, "user.suspend", "user", user.id, reason)


def reactivate_user(db: Session, user: User, admin: User) -> None:
    user.status = UserStatus.ACTIVE
    user.status_reason = None
    if not user.approved_at:
        user.approved_by = admin.id
        user.approved_at = datetime.now()
    audit(db, admin.id, "user.reactivate", "user", user.id)


def set_password(db: Session, user: User, password: str, actor_id: Optional[int]) -> None:
    """Change a password and log the user out of every session. Raises ValueError if weak."""
    problem = password_problem(password)
    if problem:
        raise ValueError(problem)
    user.password_hash = hash_password(password)
    revoke_user_sessions(db, user.id)
    audit(db, actor_id, "user.set_password", "user", user.id)


def delete_user(db: Session, user: User, admin: User) -> None:
    # Keep the audit trail: detach references instead of losing them
    db.query(AuditLog).filter(AuditLog.actor_id == user.id).update({AuditLog.actor_id: None}, synchronize_session=False)
    db.query(User).filter(User.approved_by == user.id).update({User.approved_by: None}, synchronize_session=False)
    audit(db, admin.id, "user.delete", "user", user.id, user.email)
    db.delete(user)


# ---- Password reset ----

RESET_TOKEN_HOURS = 1


def start_password_reset(db: Session, email: str) -> None:
    """Email a reset link if the account exists (silently does nothing otherwise)"""
    user = get_user_by_email(db, email)
    if not user or user.status in (UserStatus.REJECTED, UserStatus.SUSPENDED):
        return
    token = secrets.token_urlsafe(32)
    db.add(PasswordResetToken(user_id=user.id, token_hash=sha256(token),
                              expires_at=utcnow() + timedelta(hours=RESET_TOKEN_HOURS)))
    audit(db, user.id, "user.password_reset_requested", "user", user.id)
    settings = get_settings()
    link = f"{settings.app_base_url}/reset-password?token={token}"
    send_email([user.email], f"[{settings.app_name}] Reset your password",
               f"Hi {user.name},\n\nReset your password with this link (valid {RESET_TOKEN_HOURS} hour):\n{link}\n\n"
               "If you did not ask for this, ignore this email.")
    if not email_enabled():
        logger.info(f"[email disabled] password reset link for {user.email}: {link}")


def finish_password_reset(db: Session, token: str, password: str) -> User:
    """Raises ValueError if the token is invalid/expired/used or the password is weak"""
    row = db.query(PasswordResetToken).filter(PasswordResetToken.token_hash == sha256(token)).first()
    if not row or row.used_at or row.expires_at < utcnow():
        raise ValueError("This reset link is invalid or has expired")
    user = db.get(User, row.user_id)
    set_password(db, user, password, user.id)
    row.used_at = utcnow()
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
