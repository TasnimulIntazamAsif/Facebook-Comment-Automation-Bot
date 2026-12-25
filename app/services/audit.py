# app/services/audit.py
from typing import Optional

from sqlalchemy.orm import Session

from app.models import AuditLog


def audit(db: Session, actor_id: Optional[int], action: str,
          target_type: Optional[str] = None, target_id: Optional[int] = None,
          detail: Optional[str] = None) -> None:
    """Add an audit entry to the session (committed with the caller's transaction)"""
    db.add(AuditLog(actor_id=actor_id, action=action, target_type=target_type,
                    target_id=target_id, detail=detail))
