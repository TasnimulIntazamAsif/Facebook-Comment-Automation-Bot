# app/routers/admin_settings.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from app.models import User
from app.services import google_signin

router = APIRouter(prefix="/api/admin/settings", tags=["Admin: Settings"])


class GoogleSettingsUpdate(BaseModel):
    client_id: Optional[str] = Field(None, max_length=200, description="Empty to turn Google Sign-In off")


@router.get("/google")
def get_google(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Google Sign-In client ID and where it comes from (settings page or .env)"""
    return google_signin.status(db)


@router.put("/google")
def update_google(payload: GoogleSettingsUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        google_signin.save(db, admin, payload.client_id)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    return google_signin.status(db)
