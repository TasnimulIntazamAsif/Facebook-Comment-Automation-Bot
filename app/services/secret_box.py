# app/services/secret_box.py
"""
Encrypts secrets kept in the database (the AI API key) with a key derived
from JWT_SECRET. Changing JWT_SECRET makes stored secrets unreadable, so
they have to be entered again.
"""
import base64
import hashlib
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


def _fernet() -> Fernet:
    digest = hashlib.sha256(("app-settings:" + get_settings().jwt_secret).encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plain: str) -> str:
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: Optional[str]) -> Optional[str]:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None  # JWT_SECRET changed since it was saved


def hint(secret: Optional[str]) -> Optional[str]:
    """Safe-to-show hint such as 'sk-…a1b2'"""
    if not secret:
        return None
    return f"{secret[:3]}…{secret[-4:]}" if len(secret) > 10 else "…"
