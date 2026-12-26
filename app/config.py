# app/config.py
"""All settings come from environment variables / .env (see .env.example)."""
from functools import lru_cache
from pathlib import Path
from typing import List, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore")

    # Application
    app_name: str = "Facebook Automation"
    app_base_url: str = "http://localhost:8000"  # used in emails (reset links)
    log_level: str = "INFO"
    timezone: str = "Asia/Dhaka"  # database timestamps (now()) use this zone, same as the app's local time

    # Database
    database_url: str
    database_pool_size: int = 10
    database_max_overflow: int = 20

    # Auth
    jwt_secret: str = "change-me"  # MUST be set in production
    access_token_minutes: int = 30
    refresh_token_days: int = 14
    cookie_secure: bool = False  # set true when served over HTTPS
    google_client_id: Optional[str] = None
    api_docs: bool = True  # /docs, /redoc and /openapi.json; set false on a public server

    # First admin (created on startup if no admin exists)
    admin_email: Optional[str] = None
    admin_password: Optional[str] = None
    admin_name: str = "Admin"

    # Email (optional - in-app notifications work without it)
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from: Optional[str] = None

    # CORS - "*" or comma-separated origins
    cors_origins: str = "*"

    # ADB / automation
    adb_path: str = "adb"
    facebook_package: str = "com.facebook.katana"
    max_retry_attempts: int = 3
    comment_delay_min: int = 30
    comment_delay_max: int = 60
    page_load_timeout: int = 15

    @property
    def jwt_secret_problem(self) -> str:
        """Why JWT_SECRET is unsafe, or '' if it is fine"""
        if not self.jwt_secret or self.jwt_secret == "change-me":
            return "JWT_SECRET is not set"
        if len(self.jwt_secret) < 32:
            return "JWT_SECRET is too short (use at least 32 characters)"
        return ""

    @property
    def cors_origin_list(self) -> List[str]:
        raw = self.cors_origins.strip()
        return ["*"] if raw == "*" else [o.strip() for o in raw.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
