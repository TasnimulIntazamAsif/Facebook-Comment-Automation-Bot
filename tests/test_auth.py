# tests/test_auth.py
import pytest
from fastapi.testclient import TestClient

from app.auth.google import GoogleIdentity
from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import User, UserRole, UserStatus
from app.services import users as users_service
from app.services.users import create_user

PW = "secret123"


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    c = TestClient(app)  # no context manager: skips startup (bot / first-admin)
    yield c
    app.dependency_overrides.clear()
    limiter.enabled = True


@pytest.fixture
def admin(db):
    user = create_user(db, "pytest-admin@example.com", "Admin", PW, role=UserRole.ADMIN, status=UserStatus.ACTIVE)
    db.commit()
    return user


def login(client, email, password=PW):
    return client.post("/auth/login", json={"email": email, "password": password})


def as_admin(db, admin):
    c = TestClient(app)
    assert login(c, admin.email).status_code == 200
    return c


def signup(client, email="pytest-user@example.com", name="User"):
    return client.post("/auth/signup", json={"email": email, "name": name, "password": PW})


# ---- signup / pending ----

def test_signup_creates_pending_account_with_limited_access(client):
    r = signup(client)
    assert r.status_code == 201
    assert r.json()["status"] == "pending"
    assert client.get("/auth/me").json()["email"] == "pytest-user@example.com"
    # pending: no app, no admin
    assert client.get("/app", follow_redirects=False).headers["location"] == "/pending"
    assert client.get("/pending").status_code == 200
    assert client.get("/api/admin/users").status_code == 403


def test_signup_duplicate_and_weak_password(client):
    assert signup(client).status_code == 201
    assert signup(TestClient(app)).status_code == 400
    r = client.post("/auth/signup", json={"email": "weak@example.com", "name": "W", "password": "123"})
    assert r.status_code == 400


# ---- login ----

def test_login_wrong_password_and_unknown_email(client, admin):
    assert login(client, admin.email, "wrongpass1").status_code == 401
    assert login(client, "nobody@example.com").status_code == 401
    assert client.get("/auth/me").status_code == 401


def test_login_sets_cookies_and_routes_by_role(client, admin):
    r = login(client, admin.email)
    assert r.status_code == 200 and r.json()["role"] == "admin"
    assert "access_token" in r.cookies and "refresh_token" in r.cookies
    assert client.get("/", follow_redirects=False).headers["location"] == "/admin/dashboard"
    assert client.get("/admin").status_code == 200
    assert client.get("/admin/users").status_code == 200


def test_anonymous_is_sent_to_login(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"
    r = client.get("/admin/users", follow_redirects=False)
    assert r.headers["location"] == "/login?next=/admin/users"
    assert client.get("/login").status_code == 200
    assert client.get("/api/admin/config").status_code == 401
    assert client.get("/api/admin/users").status_code == 401


# ---- approval ----

def test_admin_approves_user_then_user_has_app_but_not_admin(client, db, admin):
    uid = signup(client).json()["id"]
    a = as_admin(db, admin)
    pending = a.get("/api/admin/users?status_filter=pending").json()
    assert [u["id"] for u in pending["users"]] == [uid] and pending["counts"]["pending"] == 1

    assert a.post(f"/api/admin/users/{uid}/approve").json()["status"] == "active"
    assert a.post(f"/api/admin/users/{uid}/approve").status_code == 400  # not pending any more

    assert client.get("/app").status_code == 200
    assert client.get("/admin", follow_redirects=False).headers["location"] == "/app"
    assert client.get("/api/admin/users").status_code == 403
    assert client.get("/api/admin/config").status_code == 403


def test_reject_blocks_login_with_reason(client, db, admin):
    uid = signup(client).json()["id"]
    a = as_admin(db, admin)
    a.post(f"/api/admin/users/{uid}/reject", json={"reason": "Unknown person"})
    # existing session is dead immediately
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/refresh").status_code == 401
    r = login(TestClient(app), "pytest-user@example.com")
    assert r.status_code == 403 and "Unknown person" in r.json()["detail"]


def test_suspend_and_reactivate(client, db, admin):
    uid = signup(client).json()["id"]
    a = as_admin(db, admin)
    a.post(f"/api/admin/users/{uid}/approve")
    assert a.post(f"/api/admin/users/{uid}/suspend", json={"reason": "spam"}).json()["status"] == "suspended"
    assert client.get("/auth/me").status_code == 401
    assert login(TestClient(app), "pytest-user@example.com").status_code == 403
    assert a.post(f"/api/admin/users/{uid}/reactivate").json()["status"] == "active"
    assert login(TestClient(app), "pytest-user@example.com").status_code == 200


def test_admin_cannot_suspend_or_delete_self_or_last_admin(client, db, admin):
    a = as_admin(db, admin)
    assert a.post(f"/api/admin/users/{admin.id}/suspend", json={}).status_code == 400
    assert a.delete(f"/api/admin/users/{admin.id}").status_code == 400
    assert a.patch(f"/api/admin/users/{admin.id}", json={"role": "user"}).status_code == 400


def test_admin_create_and_delete_user(client, db, admin):
    a = as_admin(db, admin)
    r = a.post("/api/admin/users", json={"email": "made@example.com", "name": "Made", "password": PW, "role": "user"})
    assert r.status_code == 201 and r.json()["status"] == "active"
    c = TestClient(app)
    assert login(c, "made@example.com").status_code == 200
    assert c.get("/app").status_code == 200
    assert a.delete(f"/api/admin/users/{r.json()['id']}").status_code == 200
    assert c.get("/auth/me").status_code == 401


def test_user_cannot_use_admin_user_api(client, db, admin):
    uid = signup(client).json()["id"]
    as_admin(db, admin).post(f"/api/admin/users/{uid}/approve")
    assert client.post(f"/api/admin/users/{admin.id}/suspend", json={}).status_code == 403
    assert client.post("/api/admin/users", json={"email": "x@example.com", "name": "X", "password": PW}).status_code == 403
    assert client.patch(f"/api/admin/users/{uid}", json={"role": "admin"}).status_code == 403


# ---- sessions ----

def test_refresh_issues_new_access_token_and_logout_revokes(client, admin):
    login(client, admin.email)
    client.cookies.delete("access_token")  # simulate expiry
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/refresh").status_code == 200
    assert client.get("/auth/me").status_code == 200

    refresh_cookie = client.cookies.get("refresh_token")
    assert client.post("/auth/logout").status_code == 200
    other = TestClient(app)
    other.cookies.set("refresh_token", refresh_cookie, path="/auth")
    assert other.post("/auth/refresh").status_code == 401


def test_bearer_token_works_and_garbage_token_does_not(client, admin):
    token = login(client, admin.email).cookies["access_token"]
    c = TestClient(app)
    assert c.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert c.get("/auth/me", headers={"Authorization": "Bearer not-a-token"}).status_code == 401


# ---- passwords ----

def test_change_password_logs_out_other_sessions(client, admin):
    login(client, admin.email)
    other = TestClient(app)
    login(other, admin.email)
    r = client.post("/auth/change-password", json={"current_password": "wrongpass1", "new_password": "newpass123"})
    assert r.status_code == 400
    r = client.post("/auth/change-password", json={"current_password": PW, "new_password": "newpass123"})
    assert r.status_code == 200
    other.cookies.delete("access_token")
    assert other.post("/auth/refresh").status_code == 401  # other session revoked
    assert client.get("/auth/me").status_code == 200       # this one kept
    assert login(TestClient(app), admin.email, "newpass123").status_code == 200


def test_password_reset_flow(client, admin, monkeypatch):
    sent = []
    monkeypatch.setattr(users_service, "send_email", lambda to, subject, body: sent.append(body))
    r = client.post("/auth/forgot-password", json={"email": admin.email})
    assert r.status_code == 200
    # unknown emails get the same answer and no email
    assert client.post("/auth/forgot-password", json={"email": "nobody@example.com"}).json() == r.json()
    assert len(sent) == 1
    token = sent[0].split("token=")[1].split()[0]

    assert client.post("/auth/reset-password", json={"token": token, "password": "123"}).status_code == 400
    assert client.post("/auth/reset-password", json={"token": token, "password": "reset1234"}).status_code == 200
    assert client.post("/auth/reset-password", json={"token": token, "password": "again1234"}).status_code == 400
    assert login(TestClient(app), admin.email, "reset1234").status_code == 200
    assert login(TestClient(app), admin.email, PW).status_code == 401


# ---- Google ----

def fake_google(monkeypatch, **kw):
    identity = GoogleIdentity(sub=kw.get("sub", "g-123"), email=kw.get("email", "guser@example.com"),
                              email_verified=kw.get("verified", True), name="G User")
    monkeypatch.setattr("app.routers.auth.verify_google_token", lambda token, client_id=None: identity)


def test_google_signup_creates_pending_account(client, db, monkeypatch):
    fake_google(monkeypatch)
    r = client.post("/auth/google", json={"credential": "x"})
    assert r.status_code == 200 and r.json()["status"] == "pending" and r.json()["google_linked"]
    user = db.query(User).filter(User.email == "guser@example.com").one()
    assert user.password_hash is None
    # same Google account logs into the same user
    assert TestClient(app).post("/auth/google", json={"credential": "x"}).json()["id"] == user.id


def test_google_links_existing_email_account(client, db, admin, monkeypatch):
    fake_google(monkeypatch, email=admin.email, sub="g-admin")
    r = client.post("/auth/google", json={"credential": "x"})
    assert r.json()["id"] == admin.id and r.json()["role"] == "admin" and r.json()["google_linked"]


def test_google_unverified_email_rejected(client, monkeypatch):
    fake_google(monkeypatch, verified=False)
    assert client.post("/auth/google", json={"credential": "x"}).status_code == 401


def test_google_disabled_without_client_id(client):
    r = client.post("/auth/google", json={"credential": "x"})
    assert r.status_code == 401 and "not configured" in r.json()["detail"]


# ---- Google Sign-In settings (admin UI) ----

GOOD_ID = "1234567890-abcdefghijklmnop.apps.googleusercontent.com"


def clear_google_setting(db):
    from app.models import AppSetting
    db.query(AppSetting).filter(AppSetting.key == "auth.google_client_id").delete(synchronize_session=False)
    db.commit()


def test_admin_sets_google_client_id_and_login_page_gets_it(client, db, admin, monkeypatch):
    clear_google_setting(db)
    monkeypatch.setattr("app.services.google_signin.get_settings",
                        lambda: type("S", (), {"google_client_id": None})())
    assert client.get("/auth/config").json()["google_client_id"] is None
    a = as_admin(db, admin)
    st = a.get("/api/admin/settings/google").json()
    assert st == {"client_id": None, "enabled": False, "source": None}

    assert a.put("/api/admin/settings/google", json={"client_id": "not-a-client-id"}).status_code == 400
    st = a.put("/api/admin/settings/google", json={"client_id": GOOD_ID}).json()
    assert st == {"client_id": GOOD_ID, "enabled": True, "source": "settings"}
    assert TestClient(app).get("/auth/config").json()["google_client_id"] == GOOD_ID

    # the Google login uses the saved client ID
    seen = {}

    def fake_verify(token, client_id=None):
        seen["client_id"] = client_id
        raise ValueError("bad token")
    monkeypatch.setattr("app.routers.auth.verify_google_token", fake_verify)
    TestClient(app).post("/auth/google", json={"credential": "x"})
    assert seen["client_id"] == GOOD_ID

    st = a.put("/api/admin/settings/google", json={"client_id": ""}).json()
    assert st["enabled"] is False


def test_google_settings_are_admin_only(client, db, admin):
    uid = signup(client).json()["id"]
    as_admin(db, admin).post(f"/api/admin/users/{uid}/approve")
    assert client.get("/api/admin/settings/google").status_code == 403
    assert client.put("/api/admin/settings/google", json={"client_id": GOOD_ID}).status_code == 403
