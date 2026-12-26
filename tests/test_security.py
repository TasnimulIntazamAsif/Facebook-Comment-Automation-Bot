# tests/test_security.py
"""
Route-by-route access checks. Every route in the app must be listed here as
public, user-only or admin-only; adding a route without classifying it fails
test_every_route_is_classified, so nothing new can ship unprotected by accident.
"""
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import UserRole, UserStatus
from app.services import campaigns as campaign_svc
from app.services.users import create_user

PW = "secret123"

# Anyone may call these
PUBLIC_API = {
    "/health", "/auth/config", "/auth/signup", "/auth/login", "/auth/google", "/auth/refresh",
    "/auth/logout", "/auth/forgot-password", "/auth/reset-password",
}
PUBLIC_PAGES = {"/", "/login", "/signup", "/forgot-password", "/reset-password", "/favicon.ico"}
# Any logged-in account (some only once approved)
USER_API_PREFIXES = ("/auth/me", "/auth/change-password", "/api/campaigns", "/api/notifications")
# Admins only
ADMIN_API_PREFIX = "/api/admin/"
# HTML pages that need a login
PRIVATE_PAGE_PATTERN = re.compile(r"^/(pending|account|app|admin)(/|$)")


def routes():
    return [r for r in app.routes if isinstance(r, APIRoute)]


def concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "999999", path)


def classify(route: APIRoute) -> str:
    p = route.path
    if p in PUBLIC_API or p in PUBLIC_PAGES:
        return "public"
    if p.startswith(ADMIN_API_PREFIX):
        return "admin"
    if p.startswith(USER_API_PREFIXES):
        return "user"
    if not route.include_in_schema and PRIVATE_PAGE_PATTERN.match(p):
        return "page"
    return "unclassified"


@pytest.fixture
def env(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    monkeypatch.setattr(campaign_svc, "send_email", lambda *a, **k: None)

    def make(email, role=UserRole.USER):
        create_user(db, email, email.split("@")[0], PW, role=role, status=UserStatus.ACTIVE)
        db.commit()
        c = TestClient(app)
        assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
        return c

    yield make
    app.dependency_overrides.clear()
    limiter.enabled = True


def call(client, route: APIRoute, method: str):
    return client.request(method, concrete(route.path), json={}, follow_redirects=False)


def test_every_route_is_classified():
    unclassified = [f"{sorted(r.methods)} {r.path}" for r in routes() if classify(r) == "unclassified"]
    assert not unclassified, f"Classify these routes in tests/test_security.py: {unclassified}"


def test_admin_api_blocks_anonymous_and_normal_users(env):
    user = env("sec-user@example.com")
    anon = TestClient(app)
    checked = 0
    for r in routes():
        if classify(r) != "admin":
            continue
        for m in r.methods:
            assert call(anon, r, m).status_code == 401, f"anonymous {m} {r.path}"
            assert call(user, r, m).status_code == 403, f"user {m} {r.path}"
            checked += 1
    assert checked > 30  # sanity: the admin API is big


def test_user_api_blocks_anonymous(env):
    anon = TestClient(app)
    checked = 0
    for r in routes():
        if classify(r) != "user":
            continue
        for m in r.methods:
            assert call(anon, r, m).status_code == 401, f"anonymous {m} {r.path}"
            checked += 1
    assert checked >= 8


def test_private_pages_send_anonymous_to_login():
    anon = TestClient(app)
    for r in routes():
        if classify(r) == "page":
            res = anon.get(concrete(r.path), follow_redirects=False)
            assert res.status_code == 303 and res.headers["location"].startswith("/login?next="), r.path


def test_pending_user_is_limited_to_own_account(db, env, monkeypatch):
    pending_client = TestClient(app)
    r = pending_client.post("/auth/signup", json={"email": "sec-pending@example.com", "name": "P", "password": PW})
    assert r.status_code == 201
    assert pending_client.get("/auth/me").status_code == 200
    for path in ("/api/campaigns", "/api/notifications", "/api/admin/users", "/api/admin/dashboard"):
        assert pending_client.get(path).status_code == 403, path


def test_user_cannot_touch_another_users_campaign(env, monkeypatch):
    monkeypatch.setattr(campaign_svc, "configured_devices", lambda: ["10.7.0.1:5555"])
    alice, bob = env("sec-alice@example.com"), env("sec-bob@example.com")
    cid = alice.post("/api/campaigns", json={"post_url": "https://www.facebook.com/share/p/sec/",
                                             "requested_actions": ["like"]}).json()["id"]
    checked = 0
    for r in routes():
        if not r.path.startswith("/api/campaigns/{campaign_id}"):
            continue
        for m in r.methods:
            body = {"post_url": "https://www.facebook.com/share/p/x/", "requested_actions": ["like"], "note": "x"}
            res = bob.request(m, r.path.replace("{campaign_id}", str(cid)), json=body)
            assert res.status_code == 404, f"bob {m} {r.path} -> {res.status_code}"
            checked += 1
    assert checked >= 5
    # and Alice's campaign is unchanged
    assert alice.get(f"/api/campaigns/{cid}").json()["status"] == "submitted"


def test_security_headers_on_pages_and_api():
    c = TestClient(app)
    page = c.get("/login")
    assert page.headers["x-frame-options"] == "DENY"
    assert page.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    api = c.get("/health")
    assert api.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in api.headers  # JSON needs no CSP


def test_auth_cookies_are_httponly(env):
    c = TestClient(app)
    create = env("sec-cookie@example.com")
    r = c.post("/auth/login", json={"email": "sec-cookie@example.com", "password": PW})
    cookies = r.headers.get_list("set-cookie")
    assert cookies and all("httponly" in ck.lower() and "samesite=lax" in ck.lower() for ck in cookies)


def test_password_hashes_never_leave_the_server(env):
    admin = env("sec-admin@example.com", UserRole.ADMIN)
    for res in (admin.get("/auth/me"), admin.get("/api/admin/users")):
        assert "password_hash" not in res.text and "$argon2" not in res.text


def test_weak_jwt_secret_is_detected():
    from app.config import Settings
    assert Settings(database_url="postgresql://x", jwt_secret="change-me").jwt_secret_problem
    assert Settings(database_url="postgresql://x", jwt_secret="short").jwt_secret_problem
    assert Settings(database_url="postgresql://x", jwt_secret="x" * 40).jwt_secret_problem == ""
