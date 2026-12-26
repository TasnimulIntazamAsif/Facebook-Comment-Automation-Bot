# tests/test_overview.py
"""In-app notifications, audit log and admin dashboard."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import AutomationRun, PostAction, UserRole, UserStatus
from app.services import campaigns as campaign_svc
from app.services import users as users_svc
from app.services.runs import ensure_devices
from app.services.users import create_user

PW = "secret123"
DEVICES = ["10.8.0.1:5555", "10.8.0.2:5555"]
URL = "https://www.facebook.com/share/p/overview1/"


@pytest.fixture
def env(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    monkeypatch.setattr(campaign_svc, "configured_devices", lambda: DEVICES)
    monkeypatch.setattr(campaign_svc, "send_email", lambda *a, **k: None)
    monkeypatch.setattr(users_svc, "send_email", lambda *a, **k: None)

    def make(email, role=UserRole.USER):
        create_user(db, email, email.split("@")[0], PW, role=role, status=UserStatus.ACTIVE)
        db.commit()
        c = TestClient(app)
        assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
        return c

    yield {"db": db, "make": make}
    app.dependency_overrides.clear()
    limiter.enabled = True


def titles(client):
    return [n["title"] for n in client.get("/api/notifications").json()["items"]]


# ---------------- notifications ----------------

def test_signup_and_approval_notify(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    newbie = TestClient(app)
    uid = newbie.post("/auth/signup", json={"email": "newbie@example.com", "name": "Newbie", "password": PW}).json()["id"]
    res = admin.get("/api/notifications").json()
    assert res["unread"] == 1 and "Newbie" in res["items"][0]["title"]
    assert res["items"][0]["link"] == "/admin/users?status=pending"

    admin.post(f"/api/admin/users/{uid}/approve")
    assert titles(newbie)[0] == "Welcome! Your account is approved"


def test_campaign_flow_notifies_the_right_side(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    user = env["make"]("ouser@example.com")
    cid = user.post("/api/campaigns", json={"post_url": URL, "requested_actions": ["like"], "title": "Promo"}).json()["id"]
    assert titles(admin)[0] == "New campaign request: Promo"
    assert titles(user) == []

    admin.put(f"/api/admin/campaigns/{cid}/plan", json={"actions": ["like"], "devices": [{"device_ip": DEVICES[0]}]})
    admin.post(f"/api/admin/campaigns/{cid}/propose", json={})
    n = user.get("/api/notifications").json()["items"][0]
    assert n["title"] == "Your plan is ready: Promo" and n["link"] == f"/app/campaigns/{cid}"

    v = user.get(f"/api/campaigns/{cid}").json()["proposal_version"]
    user.post(f"/api/campaigns/{cid}/approve", json={"version": v})
    assert titles(admin)[0] == "Plan approved: Promo"


def test_notifications_are_private_and_can_be_marked_read(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    alice, bob = env["make"]("alice@example.com"), env["make"]("bob@example.com")
    for t in ("A1", "A2"):
        alice.post("/api/campaigns", json={"post_url": URL, "requested_actions": ["like"], "title": t})
    assert bob.get("/api/notifications").json() == {"items": [], "unread": 0}

    res = admin.get("/api/notifications").json()
    assert res["unread"] == 2
    first = res["items"][0]["id"]
    assert admin.post("/api/notifications/read", json={"ids": [first]}).json()["unread"] == 1
    # someone else's ids are ignored
    assert bob.post("/api/notifications/read", json={"ids": [res["items"][1]["id"]]}).json()["unread"] == 0
    assert admin.get("/api/notifications").json()["unread"] == 1
    assert admin.post("/api/notifications/read", json={}).json()["unread"] == 0
    assert TestClient(app).get("/api/notifications").status_code == 401


# ---------------- audit log ----------------

def test_audit_log_filters_and_labels(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    user = env["make"]("ouser@example.com")
    cid = user.post("/api/campaigns", json={"post_url": URL, "requested_actions": ["like"], "title": "Audit me"}).json()["id"]

    res = admin.get("/api/admin/audit?action=campaign.").json()
    item = next(i for i in res["items"] if i["action"] == "campaign.submitted" and i["target_id"] == cid)
    assert item["action_label"] == "Campaign requested"
    assert item["actor"]["email"] == "ouser@example.com"
    assert item["target_label"] == "Audit me" and item["target_link"] == f"/admin/campaigns/{cid}"
    assert all(i["action"].startswith("campaign.") for i in res["items"])

    by_user = admin.get("/api/admin/audit?q=ouser@example.com").json()["items"]
    assert by_user and all(i["actor"] and i["actor"]["email"] == "ouser@example.com" or "ouser" in (i["detail"] or "")
                           for i in by_user)
    page = admin.get("/api/admin/audit?page_size=1").json()
    assert len(page["items"]) == 1 and page["total"] >= 3
    assert any(a["value"] == "campaign.submitted" for a in page["actions"])
    assert user.get("/api/admin/audit").status_code == 403


# ---------------- dashboard ----------------

def test_dashboard_numbers(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    user = env["make"]("ouser@example.com")
    user.post("/api/campaigns", json={"post_url": URL, "requested_actions": ["like"]})
    db = env["db"]
    dev = ensure_devices(db, [DEVICES[0]])[DEVICES[0]]
    run = AutomationRun(kind="manual", status="completed", start_time=datetime.now())
    db.add(run)
    db.flush()
    now = datetime.now()
    db.add_all([
        PostAction(run_id=run.id, device_id=dev.id, action_type="like", post_url=URL, status="success", executed_at=now),
        PostAction(run_id=run.id, device_id=dev.id, action_type="comment", post_url=URL, status="failed",
                   error_message="Comment box not found", executed_at=now),
    ])
    db.commit()

    d = admin.get("/api/admin/dashboard").json()
    assert d["users"]["active"] >= 2
    assert d["campaigns"]["submitted"] >= 1 and d["campaigns"]["needs_attention"] >= 1
    assert d["actions_today"]["like"]["success"] >= 1 and d["actions_today"]["comment"]["failed"] >= 1
    assert len(d["daily"]) == 7 and d["daily"][-1]["date"] == now.date().isoformat()
    assert d["daily"][-1]["like"] >= 1
    assert any(r["reason"] == "Comment box not found" for r in d["failure_reasons"])
    assert d["devices"]["configured"] >= 0 and "worker" in d and len(d["recent"]) > 0
    assert user.get("/api/admin/dashboard").status_code == 403


def test_overview_pages_protected(env):
    admin = env["make"]("oadmin@example.com", UserRole.ADMIN)
    user = env["make"]("ouser@example.com")
    assert admin.get("/admin/dashboard").status_code == 200
    assert admin.get("/admin/audit").status_code == 200
    assert user.get("/admin/dashboard", follow_redirects=False).headers["location"] == "/app"
    assert user.get("/admin/audit", follow_redirects=False).headers["location"] == "/app"
