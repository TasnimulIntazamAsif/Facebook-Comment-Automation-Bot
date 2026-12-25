# app/services/email.py
"""Send email when SMTP is configured; otherwise just log it"""
import logging
import smtplib
import threading
from email.message import EmailMessage
from typing import Iterable

from app.config import get_settings

logger = logging.getLogger(__name__)


def email_enabled() -> bool:
    s = get_settings()
    return bool(s.smtp_host and (s.smtp_from or s.smtp_user))


def _send(to: list, subject: str, body: str) -> None:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.smtp_from or s.smtp_user
    msg["To"] = ", ".join(to)
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
            smtp.starttls()
            if s.smtp_user:
                smtp.login(s.smtp_user, s.smtp_password or "")
            smtp.send_message(msg)
        logger.info(f"Email sent to {to}: {subject}")
    except Exception as e:
        logger.error(f"Email to {to} failed: {e}")


def send_email(to: Iterable[str], subject: str, body: str) -> None:
    """Fire-and-forget so a slow SMTP server never blocks a request"""
    recipients = [t for t in to if t]
    if not recipients:
        return
    if not email_enabled():
        logger.info(f"[email disabled] to={recipients} subject={subject!r}")
        return
    threading.Thread(target=_send, args=(recipients, subject, body), daemon=True).start()
