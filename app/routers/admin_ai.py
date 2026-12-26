# app/routers/admin_ai.py
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from app.limiter import limiter
from app.models import User
from app.services import ai

router = APIRouter(prefix="/api/admin/ai", tags=["Admin: AI"])


class AISettingsUpdate(BaseModel):
    provider: str
    model: Optional[str] = Field(None, max_length=100)
    base_url: Optional[str] = Field(None, max_length=300)
    api_key: Optional[str] = Field(None, max_length=500, description="Leave out to keep the saved key")
    clear_key: bool = False


class RephraseRequest(BaseModel):
    comments: List[str] = Field(..., min_length=1, max_length=50)
    count: int = Field(..., ge=1, le=ai.MAX_COMMENTS)
    instructions: Optional[str] = Field(None, max_length=500)
    avoid: List[str] = Field(default_factory=list, max_length=500, description="Comments other devices already have")


class RephraseResponse(BaseModel):
    comments: List[str]


def fail(e: ai.AIError):
    raise HTTPException(status_code=400, detail=str(e))


@router.get("/settings")
def get_settings_(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Provider, model and whether a key is saved. The key itself is never returned."""
    return ai.public_config(db)


@router.put("/settings")
def update_settings(payload: AISettingsUpdate, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    try:
        ai.save_config(db, admin, payload.provider, payload.model, payload.base_url, payload.api_key, payload.clear_key)
    except ai.AIError as e:
        db.rollback()
        fail(e)
    db.commit()
    return ai.public_config(db)


@router.post("/test", response_model=RephraseResponse)
@limiter.limit("10/minute")
def test_connection(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Rephrase two sample comments to check the key and model work"""
    try:
        comments = ai.rephrase(db, ["Great post, thanks for sharing!", "খুব ভালো উদ্যোগ"], 2)
    except ai.AIError as e:
        fail(e)
    return {"comments": comments}


@router.post("/rephrase", response_model=RephraseResponse)
@limiter.limit("30/minute")
def rephrase(request: Request, payload: RephraseRequest, admin: User = Depends(require_admin),
             db: Session = Depends(get_db)):
    """Reworded comments based on the given ones (same language), one per device and all different.
    Can return fewer than `count` if the AI keeps repeating itself."""
    try:
        comments = ai.rephrase(db, payload.comments, payload.count, payload.instructions, admin, payload.avoid)
    except ai.AIError as e:
        db.rollback()
        fail(e)
    db.commit()
    return {"comments": comments}
