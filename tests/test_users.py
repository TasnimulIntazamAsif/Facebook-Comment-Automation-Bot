# tests/test_users.py
import pytest

from app.auth.passwords import hash_password, verify_password, password_problem
from app.config import get_settings
from app.models import AuditLog, User, UserRole, UserStatus
from app.services import users as users_service
from app.services.users import create_user, ensure_first_admin, get_user_by_email

EMAIL = "pytest-user@example.test"


def test_password_hash_roundtrip():
    h = hash_password("secret123")
    assert h != "secret123"
    assert verify_password("secret123", h)
    assert not verify_password("wrong123", h)
    assert not verify_password("secret123", "")


def test_password_rules():
    assert password_problem("short1")
    assert password_problem("onlyletters")
    assert password_problem("12345678")
    assert password_problem("letters123") == ""


def test_create_user_defaults_to_pending_and_normalizes_email(db):
    user = create_user(db, "  PyTest-User@Example.TEST ", "Test", "secret123")
    assert user.email == EMAIL
    assert user.role == UserRole.USER
    assert user.status == UserStatus.PENDING
    assert user.approved_at is None
    assert get_user_by_email(db, EMAIL.upper()).id == user.id
    assert db.query(AuditLog).filter(AuditLog.target_id == user.id, AuditLog.action == "user.create").count() == 1


def test_create_user_rejects_duplicate_and_weak_password(db):
    create_user(db, EMAIL, "Test", "secret123")
    with pytest.raises(ValueError, match="already exists"):
        create_user(db, EMAIL, "Again", "secret123")
    with pytest.raises(ValueError):
        create_user(db, "other-" + EMAIL, "Weak", "123")


def test_google_only_user_has_no_password(db):
    user = create_user(db, EMAIL, "G", password=None, google_sub="1234567890")
    assert user.password_hash is None
    assert not verify_password("anything1", user.password_hash)


def test_active_user_records_approval(db):
    user = create_user(db, EMAIL, "Admin made", "secret123", status=UserStatus.ACTIVE, created_by=None)
    assert user.approved_at is not None


def test_ensure_first_admin_creates_admin_once(db, monkeypatch):
    if db.query(User).filter(User.role == UserRole.ADMIN).first():
        pytest.skip("database already has an admin")
    settings = get_settings()
    monkeypatch.setattr(settings, "admin_email", "pytest-admin@example.test")
    monkeypatch.setattr(settings, "admin_password", "adminpass123")
    monkeypatch.setattr(users_service, "get_settings", lambda: settings)
    ensure_first_admin(db)
    ensure_first_admin(db)
    admins = db.query(User).filter(User.role == UserRole.ADMIN).all()
    assert [a.email for a in admins] == ["pytest-admin@example.test"]
    assert admins[0].status == UserStatus.ACTIVE
    assert verify_password("adminpass123", admins[0].password_hash)
