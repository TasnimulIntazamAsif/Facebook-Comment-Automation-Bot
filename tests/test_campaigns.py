# tests/test_campaigns.py
import json

import pytest
from fastapi.testclient import TestClient

from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import Campaign, UserRole, UserStatus
from app.services import campaigns as svc
from app.services.users import create_user

PW = "secret123"
DEVICES = ["10.0.0.1:5555", "10.0.0.2:5555", "10.0.0.3:5555"]
URL = "https://www.facebook.com/share/p/abc123/"


@pytest.fixture
def env(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    monkeypatch.setattr(svc, "configured_devices", lambda: DEVICES)
    emails = []
    monkeypatch.setattr(svc, "send_email", lambda to, subject, body: emails.append((list(to), subject)))

    def make(email, role=UserRole.USER):
        create_user(db, email, email.split("@")[0], PW, role=role, status=UserStatus.ACTIVE)
        db.commit()
        c = TestClient(app)
        assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
        return c

    yield {"make": make, "emails": emails, "db": db}
    app.dependency_overrides.clear()
    limiter.enabled = True


def new_request(client, **kw):
    body = {"post_url": URL, "requested_actions": ["like", "comment"], "sample_comments": ["Nice!", "দারুণ অফার"],
            "requested_quantity": 2, "title": "Eid post", **kw}
    return client.post("/api/campaigns", json=body)


def good_plan(**kw):
    return {"actions": ["like", "comment"],
            "devices": [{"device_ip": DEVICES[0], "comment": "Nice!"}, {"device_ip": DEVICES[1], "comment": "দারুণ অফার"}],
            "action_delays": {"like": 0, "comment": 5}, "device_delay_min": 10, "device_delay_max": 20, **kw}


def plan_and_propose(admin, cid, message="Here is the plan"):
    assert admin.put(f"/api/admin/campaigns/{cid}/plan", json=good_plan()).status_code == 200
    r = admin.post(f"/api/admin/campaigns/{cid}/propose", json={"message": message})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- user requests ----------

def test_user_creates_request_and_sees_only_own(env):
    alice, bob = env["make"]("alice@example.com"), env["make"]("bob@example.com")
    r = new_request(alice)
    assert r.status_code == 201
    c = r.json()
    assert c["status"] == "submitted" and c["can_edit"] and c["can_cancel"] and not c["can_respond"]
    assert [e["status"] for e in c["timeline"]] == ["submitted"] and c["timeline"][0]["by"] == "You"

    assert [x["id"] for x in alice.get("/api/campaigns").json()] == [c["id"]]
    assert bob.get("/api/campaigns").json() == []
    # someone else's campaign is invisible, for every action
    cid = c["id"]
    assert bob.get(f"/api/campaigns/{cid}").status_code == 404
    assert bob.put(f"/api/campaigns/{cid}", json={"post_url": URL, "requested_actions": ["like"]}).status_code == 404
    assert bob.post(f"/api/campaigns/{cid}/cancel").status_code == 404
    assert bob.post(f"/api/campaigns/{cid}/approve", json={}).status_code == 404
    assert bob.post(f"/api/campaigns/{cid}/request-changes", json={"note": "x"}).status_code == 404


def test_request_validation(env):
    alice = env["make"]("alice@example.com")
    assert new_request(alice, post_url="https://evil.example.com/p/1").status_code == 422
    assert new_request(alice, sample_comments=["  "]).status_code == 422          # comments wanted but none given
    assert new_request(alice, requested_actions=[]).status_code == 422
    r = new_request(alice, requested_actions=["like"], sample_comments=[])        # likes only: no comments needed
    assert r.status_code == 201


def test_new_request_emails_admins(env):
    env["make"]("admin@example.com", UserRole.ADMIN)
    new_request(env["make"]("alice@example.com"))
    assert any("admin@example.com" in to and "New campaign request" in subj for to, subj in env["emails"])


def test_user_and_anonymous_cannot_use_admin_campaign_api(env):
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    assert alice.get("/api/admin/campaigns").status_code == 403
    assert alice.put(f"/api/admin/campaigns/{cid}/plan", json=good_plan()).status_code == 403
    assert alice.post(f"/api/admin/campaigns/{cid}/propose", json={}).status_code == 403
    assert TestClient(app).get("/api/campaigns").status_code == 401


# ---------- admin planning ----------

def test_propose_requires_valid_plan(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    cid = new_request(env["make"]("alice@example.com")).json()["id"]
    assert admin.post(f"/api/admin/campaigns/{cid}/propose", json={}).status_code == 409   # no plan yet

    bad_plans = [
        good_plan(actions=[]),
        good_plan(devices=[]),
        good_plan(devices=[{"device_ip": "9.9.9.9:5555", "comment": "x"}]),               # unknown device
        good_plan(devices=[{"device_ip": DEVICES[0], "comment": ""}]),                    # comment missing
        good_plan(devices=[{"device_ip": DEVICES[0], "comment": "a"}, {"device_ip": DEVICES[0], "comment": "b"}]),
        good_plan(device_delay_min=50, device_delay_max=10),
        good_plan(start_at="2020-01-01T10:00:00"),
    ]
    for plan in bad_plans:
        assert admin.put(f"/api/admin/campaigns/{cid}/plan", json=plan).status_code == 200  # drafts may be incomplete
        r = admin.post(f"/api/admin/campaigns/{cid}/propose", json={})
        assert r.status_code == 409, plan
    assert admin.get(f"/api/admin/campaigns/{cid}").json()["status"] == "submitted"


def test_full_flow_propose_approve(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]

    board = admin.get("/api/admin/campaigns?status_filter=attention").json()
    # real campaigns may need attention too
    assert cid in [x["id"] for x in board["campaigns"]] and board["needs_attention"] == len(board["campaigns"])

    a = plan_and_propose(admin, cid)
    assert a["status"] == "proposed" and not a["plan_differs_from_proposal"]
    assert any("alice@example.com" in to and "plan is ready" in subj for to, subj in env["emails"])

    view = alice.get(f"/api/campaigns/{cid}").json()
    assert view["status"] == "proposed" and view["can_respond"] and not view["can_edit"]
    p = view["proposal"]
    assert (p["likes"], p["comments"], p["shares"]) == (2, 2, 0)
    assert p["comment_texts"] == ["Nice!", "দারুণ অফার"]
    assert view["admin_message"] == "Here is the plan"
    # the user never sees device data
    raw = json.dumps(view)
    assert not any(ip.split(":")[0] in raw for ip in DEVICES)
    assert "device" not in raw.lower()

    assert alice.post(f"/api/campaigns/{cid}/approve", json={"version": "stale"}).status_code == 409
    r = alice.post(f"/api/campaigns/{cid}/approve", json={"version": view["proposal_version"]})
    assert r.status_code == 200 and r.json()["status"] == "user_approved"
    assert any("Plan approved" in subj for _, subj in env["emails"])
    assert alice.post(f"/api/campaigns/{cid}/cancel").status_code == 409   # too late to cancel
    assert [e["status"] for e in r.json()["timeline"]] == ["submitted", "proposed", "user_approved"]


def test_request_changes_then_revised_proposal(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    plan_and_propose(admin, cid)

    assert alice.post(f"/api/campaigns/{cid}/request-changes", json={"note": ""}).status_code == 422
    r = alice.post(f"/api/campaigns/{cid}/request-changes", json={"note": "Only 1 account please"})
    assert r.json()["status"] == "changes_requested" and r.json()["can_edit"]
    assert any("Changes requested" in subj for _, subj in env["emails"])

    # the user may edit the request now
    edit = {"post_url": URL, "requested_actions": ["like"], "requested_quantity": 1}
    assert alice.put(f"/api/campaigns/{cid}", json=edit).json()["requested_quantity"] == 1

    admin.put(f"/api/admin/campaigns/{cid}/plan", json=good_plan(actions=["like"], devices=[{"device_ip": DEVICES[2]}]))
    a = admin.post(f"/api/admin/campaigns/{cid}/propose", json={"message": "Updated"}).json()
    assert a["status"] == "proposed" and a["admin_message"] == "Updated"
    assert alice.get(f"/api/campaigns/{cid}").json()["proposal"]["likes"] == 1


def test_editing_after_approval_needs_new_approval(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    plan_and_propose(admin, cid)
    v = alice.get(f"/api/campaigns/{cid}").json()["proposal_version"]
    alice.post(f"/api/campaigns/{cid}/approve", json={"version": v})

    # saving a draft doesn't change what was approved
    admin.put(f"/api/admin/campaigns/{cid}/plan", json=good_plan(devices=[{"device_ip": DEVICES[0], "comment": "New text"}]))
    a = admin.get(f"/api/admin/campaigns/{cid}").json()
    assert a["status"] == "user_approved" and a["plan_differs_from_proposal"]
    assert alice.get(f"/api/campaigns/{cid}").json()["proposal"]["comment_texts"] == ["Nice!", "দারুণ অফার"]

    a = admin.post(f"/api/admin/campaigns/{cid}/propose", json={}).json()
    assert a["status"] == "proposed" and a["approved_at"] is None
    assert alice.get(f"/api/campaigns/{cid}").json()["proposal"]["comment_texts"] == ["New text"]


def test_user_cannot_edit_after_proposal(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    plan_and_propose(admin, cid)
    r = alice.put(f"/api/campaigns/{cid}", json={"post_url": URL, "requested_actions": ["like"]})
    assert r.status_code == 409


def test_reject_and_cancel(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")

    cid = new_request(alice).json()["id"]
    assert admin.post(f"/api/admin/campaigns/{cid}/reject", json={"reason": ""}).status_code == 422
    r = admin.post(f"/api/admin/campaigns/{cid}/reject", json={"reason": "Post not allowed"})
    assert r.json()["status"] == "rejected"
    view = alice.get(f"/api/campaigns/{cid}").json()
    assert view["reject_reason"] == "Post not allowed" and not view["can_cancel"] and not view["can_edit"]
    assert any("declined" in subj for _, subj in env["emails"])
    # nothing more can happen to a rejected campaign
    assert admin.post(f"/api/admin/campaigns/{cid}/propose", json={}).status_code == 409
    assert admin.put(f"/api/admin/campaigns/{cid}/plan", json=good_plan()).status_code == 409
    assert alice.post(f"/api/campaigns/{cid}/cancel").status_code == 409

    cid2 = new_request(alice).json()["id"]
    assert alice.post(f"/api/campaigns/{cid2}/cancel").json()["status"] == "cancelled"
    assert admin.post(f"/api/admin/campaigns/{cid2}/propose", json={}).status_code == 409


def test_illegal_transitions(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    assert alice.post(f"/api/campaigns/{cid}/approve", json={}).status_code == 409             # nothing proposed
    assert alice.post(f"/api/campaigns/{cid}/request-changes", json={"note": "x"}).status_code == 409


def test_admin_list_counts_and_search(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice, bob = env["make"]("alice@example.com"), env["make"]("bob@example.com")
    # compare with what is already in the database (real campaigns may exist)
    before = admin.get("/api/admin/campaigns").json()
    count = lambda res, k: res["counts"].get(k, 0)
    c1 = new_request(alice).json()["id"]
    new_request(bob, title="Bob campaign")
    plan_and_propose(admin, c1)
    res = admin.get("/api/admin/campaigns").json()
    assert count(res, "proposed") - count(before, "proposed") == 1
    assert count(res, "submitted") - count(before, "submitted") == 1
    assert count(res, "total") - count(before, "total") == 2
    assert res["needs_attention"] - before["needs_attention"] == 1
    found = admin.get("/api/admin/campaigns?q=bob@example.com").json()["campaigns"]
    assert [x["user"]["email"] for x in found] == ["bob@example.com"]


def test_deleting_user_removes_their_campaigns(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    uid = alice.get("/auth/me").json()["id"]
    assert admin.delete(f"/api/admin/users/{uid}").status_code == 200
    env["db"].expire_all()
    assert env["db"].get(Campaign, cid) is None


def test_campaign_pages_are_protected(env):
    admin = env["make"]("admin@example.com", UserRole.ADMIN)
    alice = env["make"]("alice@example.com")
    cid = new_request(alice).json()["id"]
    assert alice.get("/app").status_code == 200
    assert alice.get(f"/app/campaigns/{cid}").status_code == 200
    assert alice.get("/app/campaigns/new").status_code == 200
    assert alice.get("/admin/campaigns", follow_redirects=False).headers["location"] == "/app"
    assert admin.get("/admin/campaigns").status_code == 200
    assert admin.get(f"/admin/campaigns/{cid}").status_code == 200
    assert admin.get("/app", follow_redirects=False).headers["location"] == "/admin/dashboard"
