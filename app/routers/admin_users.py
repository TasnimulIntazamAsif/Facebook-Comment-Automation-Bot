# app/routers/admin_users.py
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.auth.deps import require_admin
from app.database import get_db
from app.models import User, UserRole, UserStatus
from app.schemas.auth import (
    AdminCreateUserRequest, AdminSetPasswordRequest, AdminUpdateUserRequest, AdminUserListResponse,
    AdminUserResponse, OkResponse, ReasonRequest,
)
from app.services import users as users_service
from app.services.audit import audit

router = APIRouter(prefix="/api/admin/users", tags=["Admin: Users"])


def user_payload(u: User) -> dict:
    return {
        "id": u.id, "email": u.email, "name": u.name, "role": u.role, "status": u.status,
        "status_reason": u.status_reason, "google_linked": bool(u.google_sub),
        "has_password": bool(u.password_hash), "approved_at": u.approved_at,
        "last_login_at": u.last_login_at, "created_at": u.created_at,
    }


def get_user_or_404(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def not_self(user: User, admin: User, what: str) -> None:
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail=f"You cannot {what} your own account")


@router.get("", response_model=AdminUserListResponse)
def list_users(status_filter: Optional[str] = None, q: Optional[str] = None,
               admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """All accounts. Filter with ?status_filter=pending and search with ?q="""
    query = db.query(User)
    if status_filter:
        query = query.filter(User.status == status_filter)
    if q:
        like = f"%{q.strip().lower()}%"
        query = query.filter(or_(func.lower(User.email).like(like), func.lower(User.name).like(like)))
    users = query.order_by(User.created_at.desc()).all()

    counts = dict(db.query(User.status, func.count(User.id)).group_by(User.status).all())
    return {
        "users": [user_payload(u) for u in users],
        "counts": {
            "pending": counts.get(UserStatus.PENDING, 0),
            "active": counts.get(UserStatus.ACTIVE, 0),
            "rejected": counts.get(UserStatus.REJECTED, 0),
            "suspended": counts.get(UserStatus.SUSPENDED, 0),
            "total": sum(counts.values()),
        },
    }


@router.post("", response_model=AdminUserResponse, status_code=status.HTTP_201_CREATED)
def create_user(payload: AdminCreateUserRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Create an account that is approved right away"""
    try:
        user = users_service.create_user(db, payload.email, payload.name, payload.password,
                                         role=payload.role, status=UserStatus.ACTIVE, created_by=admin.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    return user_payload(user)


@router.get("/{user_id}", response_model=AdminUserResponse)
def get_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    return user_payload(get_user_or_404(db, user_id))


@router.patch("/{user_id}", response_model=AdminUserResponse)
def update_user(user_id: int, payload: AdminUpdateUserRequest,
                admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    if payload.name is not None:
        user.name = payload.name.strip()
    if payload.role is not None and payload.role != user.role:
        not_self(user, admin, "change the role of")
        audit(db, admin.id, "user.role", "user", user.id, f"{user.role} -> {payload.role}")
        user.role = payload.role
    db.commit()
    return user_payload(user)


@router.post("/{user_id}/approve", response_model=AdminUserResponse)
def approve(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    if user.status != UserStatus.PENDING:
        raise HTTPException(status_code=400, detail=f"Only pending accounts can be approved (this one is {user.status})")
    users_service.approve_user(db, user, admin)
    db.commit()
    return user_payload(user)


@router.post("/{user_id}/reject", response_model=AdminUserResponse)
def reject(user_id: int, payload: ReasonRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    if user.status != UserStatus.PENDING:
        raise HTTPException(status_code=400, detail=f"Only pending accounts can be rejected (this one is {user.status})")
    users_service.reject_user(db, user, admin, payload.reason)
    db.commit()
    return user_payload(user)


@router.post("/{user_id}/suspend", response_model=AdminUserResponse)
def suspend(user_id: int, payload: ReasonRequest, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    not_self(user, admin, "suspend")
    if user.status != UserStatus.ACTIVE:
        raise HTTPException(status_code=400, detail=f"Only active accounts can be suspended (this one is {user.status})")
    users_service.suspend_user(db, user, admin, payload.reason)
    db.commit()
    return user_payload(user)


@router.post("/{user_id}/reactivate", response_model=AdminUserResponse)
def reactivate(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    if user.status not in (UserStatus.SUSPENDED, UserStatus.REJECTED):
        raise HTTPException(status_code=400, detail=f"Only suspended or rejected accounts can be reactivated (this one is {user.status})")
    users_service.reactivate_user(db, user, admin)
    db.commit()
    return user_payload(user)


@router.post("/{user_id}/set-password", response_model=OkResponse)
def set_password(user_id: int, payload: AdminSetPasswordRequest,
                 admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    try:
        users_service.set_password(db, user, payload.password, admin.id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    db.commit()
    return {"ok": True, "message": "Password changed; the user was logged out everywhere"}


@router.delete("/{user_id}", response_model=OkResponse)
def delete(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    user = get_user_or_404(db, user_id)
    not_self(user, admin, "delete")
    if user.role == UserRole.ADMIN and db.query(User).filter(User.role == UserRole.ADMIN).count() <= 1:
        raise HTTPException(status_code=400, detail="Cannot delete the last admin")
    users_service.delete_user(db, user, admin)
    db.commit()
    return {"ok": True, "message": "User deleted"}
