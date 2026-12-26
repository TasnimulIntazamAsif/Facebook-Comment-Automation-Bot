# app/routers/notifications.py
"""The bell in the top bar: every user only ever sees their own notifications."""
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import require_active_user
from app.database import get_db
from app.models import Notification, User

router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


class NotificationItem(BaseModel):
    id: int
    kind: str
    title: str
    body: Optional[str] = None
    link: Optional[str] = None
    read: bool
    created_at: datetime


class NotificationList(BaseModel):
    items: List[NotificationItem]
    unread: int


class MarkRead(BaseModel):
    ids: Optional[List[int]] = Field(None, description="Leave out to mark everything read")


def unread_count(db: Session, user: User) -> int:
    return db.query(Notification).filter(Notification.user_id == user.id, Notification.read_at.is_(None)).count()


@router.get("", response_model=NotificationList)
def list_notifications(limit: int = 20, user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    rows = (db.query(Notification).filter(Notification.user_id == user.id)
            .order_by(Notification.id.desc()).limit(max(1, min(limit, 100))).all())
    return {
        "items": [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
                   "read": n.read_at is not None, "created_at": n.created_at} for n in rows],
        "unread": unread_count(db, user),
    }


@router.post("/read", response_model=NotificationList)
def mark_read(payload: MarkRead, user: User = Depends(require_active_user), db: Session = Depends(get_db)):
    query = db.query(Notification).filter(Notification.user_id == user.id, Notification.read_at.is_(None))
    if payload.ids is not None:
        query = query.filter(Notification.id.in_(payload.ids or [0]))
    query.update({Notification.read_at: datetime.now()}, synchronize_session=False)
    db.commit()
    return list_notifications(20, user, db)
