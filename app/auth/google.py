# app/auth/google.py
"""Verify the ID token that the Google Sign-In button gives the browser"""
from dataclasses import dataclass

from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from app.config import get_settings


@dataclass
class GoogleIdentity:
    sub: str
    email: str
    email_verified: bool
    name: str


def verify_google_token(token: str) -> GoogleIdentity:
    """Raises ValueError if the token is invalid or Google Sign-In is not configured"""
    client_id = get_settings().google_client_id
    if not client_id:
        raise ValueError("Google Sign-In is not configured")
    info = id_token.verify_oauth2_token(token, google_requests.Request(), client_id)
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("Wrong token issuer")
    return GoogleIdentity(
        sub=info["sub"],
        email=info.get("email", ""),
        email_verified=bool(info.get("email_verified")),
        name=info.get("name") or info.get("email", "").split("@")[0],
    )
