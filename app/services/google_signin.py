# app/services/google_signin.py
"""
Google Sign-In client ID: set by an admin on the Settings page (stored in
app_settings), or GOOGLE_CLIENT_ID in .env as a fallback. A client ID is
public (it is put in the login page), so it is stored as plain text.
"""
import re
from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AppSetting, User
from app.services.audit import audit

KEY = "auth.google_client_id"
CLIENT_ID_PATTERN = re.compile(r"^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$")


def client_id(db: Session) -> Optional[str]:
    row = db.get(AppSetting, KEY)
    return (row.value if row and row.value else None) or get_settings().google_client_id or None


def status(db: Session) -> dict:
    row = db.get(AppSetting, KEY)
    saved = row.value if row and row.value else None
    env = get_settings().google_client_id or None
    return {
        "client_id": saved or env,
        "enabled": bool(saved or env),
        "source": "settings" if saved else "env" if env else None,
    }


def save(db: Session, admin: User, value: Optional[str]) -> None:
    """value None/'' turns Google Sign-In off (unless GOOGLE_CLIENT_ID is set in .env)"""
    value = (value or "").strip() or None
    if value and not CLIENT_ID_PATTERN.match(value):
        raise ValueError("That doesn't look like a Google OAuth client ID "
                         "(it ends with .apps.googleusercontent.com)")
    row = db.get(AppSetting, KEY)
    if row is None:
        row = AppSetting(key=KEY)
        db.add(row)
    row.value = value
    row.updated_by = admin.id
    row.updated_at = datetime.now()
    audit(db, admin.id, "auth.google_settings", None, None, f"client_id={'set' if value else 'removed'}")
