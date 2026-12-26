# app/services/notifications.py
from typing import Iterable, List, Optional

from sqlalchemy.orm import Session

from app.models import Notification, User, UserRole, UserStatus
from app.services.email import send_email


def active_admins(db: Session) -> List[User]:
    return db.query(User).filter(User.role == UserRole.ADMIN, User.status == UserStatus.ACTIVE).all()


def notify(db: Session, users: Iterable[User], kind: str, title: str, body: Optional[str] = None,
           link: Optional[str] = None, campaign_id: Optional[int] = None,
           email_subject: Optional[str] = None, email_body: Optional[str] = None, mailer=None) -> None:
    """
    In-app notification for each user (added to the caller's transaction),
    plus an email when email_subject is given.
    """
    users = [u for u in users if u]
    for u in users:
        db.add(Notification(user_id=u.id, campaign_id=campaign_id, kind=kind, title=title[:200],
                            body=body, link=link))
    if email_subject:
        (mailer or send_email)([u.email for u in users], email_subject, email_body or body or title)
