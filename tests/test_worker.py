# tests/test_worker.py
"""Campaign runs through the worker, with a fake phone engine (no ADB)."""
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import app.automation.engine as engine_mod
from app.automation.engine import EnhancedFacebookCommentBot
from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import AutomationRun, Campaign, CampaignStatus as S, Device, PostAction, UserRole, UserStatus
from app.services import campaigns as svc
from app.services.runs import acquire_devices, ensure_devices
from app.services.users import create_user
from app.worker import Worker

PW = "secret123"
DEVICES = ["10.9.0.1:5555", "10.9.0.2:5555", "10.9.0.3:5555"]
URL = "https://www.facebook.com/share/p/worker123/"


class NoClose:
    """Lets the worker and engine 'open and close' sessions while sharing the test transaction"""

    def __init__(self, s):
        self._s = s

    def close(self):
        pass

    def __getattr__(self, name):
        return getattr(self._s, name)


class FakeBot(EnhancedFacebookCommentBot):
    """Pretends to drive phones. outcomes[(ip, action)] = (ok, msg); default success."""
    outcomes = {}
    calls = []
    stop_after_calls = None   # simulate the admin pressing Stop after N actions
    on_stop = None

    def wait(self, seconds):
        return not self.stop_requested

    def check_device_ready(self, device):
        return True

    def open_post(self, device, url):
        return True, ""

    def _do(self, device, action):
        FakeBot.calls.append((device, action))
        if FakeBot.stop_after_calls and len(FakeBot.calls) >= FakeBot.stop_after_calls:
            self.stop_requested = True
            if FakeBot.on_stop:
                FakeBot.on_stop()
        return FakeBot.outcomes.get((device, action), (True, ""))

    def like_post(self, device, url):
        return self._do(device, "like")

    def comment_on_post(self, device, url, comment):
        return self._do(device, "comment")

    def share_post(self, device, url, caption=None):
        return self._do(device, "share")


@pytest.fixture
def env(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    monkeypatch.setattr(svc, "configured_devices", lambda: DEVICES)
    emails = []
    monkeypatch.setattr(svc, "send_email", lambda to, subject, body: emails.append((list(to), subject)))
    shared = NoClose(db)
    monkeypatch.setattr(engine_mod, "get_session", lambda: shared)
    FakeBot.outcomes, FakeBot.calls, FakeBot.stop_after_calls, FakeBot.on_stop = {}, [], None, None

    def make(email, role=UserRole.USER):
        create_user(db, email, email.split("@")[0], PW, role=role, status=UserStatus.ACTIVE)
        db.commit()
        c = TestClient(app)
        assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
        return c

    admin, user = make("wadmin@example.com", UserRole.ADMIN), make("wuser@example.com")
    worker = Worker(inline=True, session_factory=lambda: shared, bot_factory=FakeBot)
    yield {"db": db, "admin": admin, "user": user, "worker": worker, "emails": emails}
    app.dependency_overrides.clear()
    limiter.enabled = True


def approved_campaign(env, actions=("like", "comment"), devices=DEVICES[:2], **plan_extra):
    admin, user = env["admin"], env["user"]
    cid = user.post("/api/campaigns", json={"post_url": URL, "requested_actions": list(actions),
                                            "sample_comments": ["Nice", "দারুণ"]}).json()["id"]
    plan = {"actions": list(actions), "devices": [{"device_ip": ip, "comment": f"Comment number {i}"} for i, ip in enumerate(devices)],
            "action_delays": {}, "device_delay_min": 0, "device_delay_max": 0, **plan_extra}
    assert admin.put(f"/api/admin/campaigns/{cid}/plan", json=plan).status_code == 200
    assert admin.post(f"/api/admin/campaigns/{cid}/propose", json={}).status_code == 200
    v = user.get(f"/api/campaigns/{cid}").json()["proposal_version"]
    assert user.post(f"/api/campaigns/{cid}/approve", json={"version": v}).json()["status"] == "user_approved"
    return cid


def status_of(env, cid):
    return env["admin"].get(f"/api/admin/campaigns/{cid}").json()


# ---------------- happy path ----------------

def test_start_runs_and_completes(env):
    cid = approved_campaign(env)
    a = env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"}).json()
    assert a["status"] == "scheduled" and not a["can_start"] and a["can_unschedule"]

    env["worker"].tick()

    a = status_of(env, cid)
    assert a["status"] == "completed", a["status"]
    assert a["progress"]["like"] == {"total": 2, "done": 2, "failed": 0, "skipped": 0, "unknown": 0, "running": 0, "waiting": 0}
    assert sorted(FakeBot.calls) == sorted([(ip, act) for ip in DEVICES[:2] for act in ("like", "comment")])
    # devices are free again
    env["db"].expire_all()
    assert env["db"].query(Device).filter(Device.locked_by_run_id.isnot(None)).count() == 0
    # timeline + emails
    statuses = [e["status"] for e in a["timeline"]]
    assert statuses[-3:] == ["scheduled", "running", "completed"]
    assert a["timeline"][-1]["by"] == "System"
    assert any("has started" in s for _, s in env["emails"]) and any("completed" in s for _, s in env["emails"])


def test_user_sees_counts_but_no_device_data(env):
    cid = approved_campaign(env)
    FakeBot.outcomes = {(DEVICES[0], "comment"): (False, "Comment box not found")}
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    view = env["user"].get(f"/api/campaigns/{cid}").json()
    assert view["status"] == "partial"
    assert view["progress"] == {"like": {"done": 2, "total": 2}, "comment": {"done": 1, "total": 2}}
    raw = json.dumps(view)
    assert "10.9.0" not in raw and "Comment box not found" not in raw


def test_results_endpoint_is_admin_only_and_complete(env):
    cid = approved_campaign(env)
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    res = env["admin"].get(f"/api/admin/campaigns/{cid}/results").json()
    assert len(res["rows"]) == 4 and all(r["status"] == "success" for r in res["rows"])
    assert len(res["runs"]) == 1 and res["runs"][0]["status"] == "completed"
    for path in ("results", ):
        assert env["user"].get(f"/api/admin/campaigns/{cid}/{path}").status_code == 403
    assert env["user"].post(f"/api/admin/campaigns/{cid}/stop").status_code == 403


# ---------------- partial + retry ----------------

def test_partial_then_retry_only_failed(env):
    cid = approved_campaign(env)
    FakeBot.outcomes = {(DEVICES[1], "comment"): (False, "Comment box not found")}
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    a = status_of(env, cid)
    assert a["status"] == "partial" and a["can_retry"]

    FakeBot.outcomes, FakeBot.calls = {}, []
    assert env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={"when": "now"}).json()["status"] == "scheduled"
    env["worker"].tick()
    assert FakeBot.calls == [(DEVICES[1], "comment")]          # only the failed one
    a = status_of(env, cid)
    assert a["status"] == "completed" and not a["can_retry"]
    assert a["progress"]["comment"]["done"] == 2
    assert len(env["admin"].get(f"/api/admin/campaigns/{cid}/results").json()["runs"]) == 2


def test_all_failed_is_failed(env):
    cid = approved_campaign(env, actions=("like",))
    FakeBot.outcomes = {(ip, "like"): (False, "Like button not found") for ip in DEVICES}
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    assert status_of(env, cid)["status"] == "failed"
    assert any("failed" in s.lower() and "wadmin@example.com" in to for to, s in env["emails"])


# ---------------- stop ----------------

def test_stop_mid_run(env):
    cid = approved_campaign(env, devices=DEVICES)
    db = env["db"]

    def admin_pressed_stop():
        db.query(Campaign).filter(Campaign.id == cid).update({Campaign.stop_requested: True})

    FakeBot.stop_after_calls, FakeBot.on_stop = 1, admin_pressed_stop
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    a = status_of(env, cid)
    assert a["status"] == "stopped"
    assert len(FakeBot.calls) == 1
    assert a["progress"]["like"]["done"] == 1 and a["progress"]["like"]["skipped"] == 2
    assert a["can_retry"]


def test_stop_only_when_running(env):
    cid = approved_campaign(env)
    assert env["admin"].post(f"/api/admin/campaigns/{cid}/stop").status_code == 409


# ---------------- scheduling ----------------

def test_future_schedule_waits_and_can_be_unscheduled(env):
    start = (datetime.now() + timedelta(hours=2)).replace(microsecond=0).isoformat()
    cid = approved_campaign(env, start_at=start)
    a = env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "planned"}).json()
    assert a["status"] == "scheduled" and a["scheduled_for"].startswith(start[:16])
    env["worker"].tick()
    assert status_of(env, cid)["status"] == "scheduled" and FakeBot.calls == []
    assert env["admin"].post(f"/api/admin/campaigns/{cid}/unschedule").json()["status"] == "user_approved"


def test_planned_start_requires_a_future_plan_time(env):
    cid = approved_campaign(env)
    r = env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "planned"})
    assert r.status_code == 400


def test_start_only_from_approved(env):
    user = env["user"]
    cid = user.post("/api/campaigns", json={"post_url": URL, "requested_actions": ["like"]}).json()["id"]
    assert env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"}).status_code == 409


# ---------------- device locks ----------------

def manual_run(db, ips, heartbeat_age=0):
    devs = ensure_devices(db, ips)
    beat = datetime.now() - timedelta(seconds=heartbeat_age)
    run = AutomationRun(kind="manual", status="running", start_time=beat, heartbeat_at=beat)
    db.add(run)
    db.flush()
    assert acquire_devices(db, run.id, ips) == []
    db.add(PostAction(run_id=run.id, device_id=devs[ips[0]].id, action_type="like", post_url=URL, status="processing"))
    db.commit()
    return run


def test_busy_device_makes_campaign_wait(env):
    db = env["db"]
    run = manual_run(db, [DEVICES[0]])
    cid = approved_campaign(env)
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    a = status_of(env, cid)
    assert a["status"] == "scheduled" and DEVICES[0] in a["waiting_reason"] and FakeBot.calls == []

    run.status = "completed"
    db.query(Device).filter(Device.locked_by_run_id == run.id).update({Device.locked_by_run_id: None})
    db.commit()
    env["worker"].tick()
    assert status_of(env, cid)["status"] == "completed"


def test_dead_manual_run_lock_is_freed(env):
    db = env["db"]
    run = manual_run(db, [DEVICES[0]], heartbeat_age=600)
    cid = approved_campaign(env)
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    assert status_of(env, cid)["status"] == "completed"
    db.refresh(run)
    assert run.status == "interrupted"
    assert db.query(PostAction).filter(PostAction.run_id == run.id).one().status == "unknown"


def test_manual_batch_refused_on_busy_device(env, monkeypatch):
    import app.main as main_mod
    monkeypatch.setattr(main_mod, "bot", FakeBot())  # the test client skips startup, which creates it
    db = env["db"]
    manual_run(db, [DEVICES[0]])
    r = env["admin"].post("/api/admin/actions/batch", json={
        "post_url": URL, "actions": ["like"], "devices": [{"device_ip": DEVICES[0]}]})
    assert r.status_code == 409 and DEVICES[0] in r.json()["detail"]


def test_device_locks_endpoint(env):
    manual_run(env["db"], [DEVICES[2]])
    locks = env["admin"].get("/api/admin/device-locks").json()
    assert locks[DEVICES[2]]["kind"] == "manual"
    assert env["user"].get("/api/admin/device-locks").status_code == 403


# ---------------- crash recovery ----------------

def test_worker_restart_marks_running_campaign_interrupted(env):
    db = env["db"]
    cid = approved_campaign(env)
    camp = db.get(Campaign, cid)
    devs = ensure_devices(db, DEVICES[:2])
    run = AutomationRun(kind="campaign", campaign_id=cid, status="running", start_time=datetime.now(),
                        heartbeat_at=datetime.now())
    db.add(run)
    db.flush()
    acquire_devices(db, run.id, DEVICES[:2])
    db.add(PostAction(run_id=run.id, device_id=devs[DEVICES[0]].id, action_type="like", post_url=URL, status="success"))
    db.add(PostAction(run_id=run.id, device_id=devs[DEVICES[0]].id, action_type="comment", post_url=URL, status="processing"))
    db.add(PostAction(run_id=run.id, device_id=devs[DEVICES[1]].id, action_type="like", post_url=URL, status="pending"))
    camp.status = S.RUNNING
    db.commit()

    env["worker"].startup()   # a new worker after a crash

    a = status_of(env, cid)
    assert a["status"] == "interrupted"
    p = a["progress"]
    assert p["like"]["done"] == 1 and p["like"]["skipped"] == 1 and p["comment"]["unknown"] == 1
    assert db.query(Device).filter(Device.locked_by_run_id == run.id).count() == 0

    # retry never repeats the action that may already have happened
    FakeBot.calls = []
    env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={"when": "now"})
    env["worker"].tick()
    assert (DEVICES[0], "comment") not in FakeBot.calls
    assert sorted(FakeBot.calls) == sorted([(DEVICES[1], "like"), (DEVICES[1], "comment")])
    assert status_of(env, cid)["status"] == "partial"   # the unknown one stays unknown


def test_worker_status_reported(env):
    env["worker"].startup()
    w = env["admin"].get("/api/admin/worker").json()
    assert w["alive"] is True
    assert env["admin"].get("/api/admin/campaigns").json()["worker"]["alive"] is True


# ---------------- retry on other devices, messages, delete ----------------

def run_with_failures(env, failures, **kw):
    cid = approved_campaign(env, **kw)
    FakeBot.outcomes = {k: (False, "Comment box not found") for k in failures}
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    env["worker"].tick()
    FakeBot.outcomes, FakeBot.calls = {}, []
    return cid


def test_retry_on_another_device_moves_only_unfinished_actions(env):
    cid = run_with_failures(env, [(DEVICES[1], "comment")])
    opt = env["admin"].get(f"/api/admin/campaigns/{cid}/retry-options").json()
    assert opt["jobs"] == [{"device_ip": DEVICES[1], "actions": ["comment"], "comment": "Comment number 1",
                            "error": "Comment box not found"}]
    # device 0 already commented on this post
    assert {d["device_ip"]: d["available"] for d in opt["devices"]} == {
        DEVICES[0]: False, DEVICES[1]: True, DEVICES[2]: True}

    r = env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={"devices": [DEVICES[2]]})
    assert r.status_code == 200, r.text
    env["worker"].tick()
    assert FakeBot.calls == [(DEVICES[2], "comment")]  # the like that worked isn't repeated
    row = env["db"].query(PostAction).join(Device).filter(Device.device_ip == DEVICES[2]).one()
    assert row.text == "Comment number 1"

    a = status_of(env, cid)
    assert a["status"] == "completed"
    assert a["progress"]["like"]["total"] == a["progress"]["comment"]["total"] == 2
    view = env["user"].get(f"/api/campaigns/{cid}").json()
    assert (view["proposal"]["likes"], view["proposal"]["comments"]) == (2, 2)
    assert sorted(view["proposal"]["comment_texts"]) == ["Comment number 0", "Comment number 1"]
    assert "10.9.0" not in json.dumps(view)


def test_retry_mix_of_same_and_other_device_and_chained_retry(env):
    cid = run_with_failures(env, [(ip, a) for ip in DEVICES[:2] for a in ("like", "comment")])
    FakeBot.outcomes = {(DEVICES[2], "comment"): (False, "no box")}
    env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={"devices": [DEVICES[2], DEVICES[0]]})
    env["worker"].tick()
    assert sorted(FakeBot.calls) == sorted([(ip, a) for ip in (DEVICES[0], DEVICES[2]) for a in ("like", "comment")])
    assert status_of(env, cid)["status"] == "partial"
    # and back to the device that failed first
    FakeBot.outcomes, FakeBot.calls = {}, []
    r = env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={"devices": [DEVICES[1]]})
    assert r.status_code == 200, r.text
    env["worker"].tick()
    assert FakeBot.calls == [(DEVICES[1], "comment")]
    assert status_of(env, cid)["status"] == "completed"


def test_retry_rejects_bad_device_choices(env):
    cid = run_with_failures(env, [(DEVICES[1], "comment")])
    url = f"/api/admin/campaigns/{cid}/retry"
    for devices, msg in ([[DEVICES[0]], "already did"], [["10.9.9.9:5555"], "Unknown devices"],
                         [DEVICES[1:], "exactly 1 device"]):
        r = env["admin"].post(url, json={"devices": devices})
        assert r.status_code == 409 and msg in r.json()["detail"]
    assert status_of(env, cid)["status"] == "partial"
    assert env["user"].get(f"/api/admin/campaigns/{cid}/retry-options").status_code == 403


def test_admin_message_reaches_the_owner(env):
    cid = run_with_failures(env, [(ip, "like") for ip in DEVICES], actions=("like",))
    url = f"/api/admin/campaigns/{cid}/message"
    assert env["admin"].post(url, json={"message": "  "}).status_code == 409
    assert env["user"].post(url, json={"message": "x"}).status_code == 403
    a = env["admin"].post(url, json={"message": "The post is private"}).json()
    assert a["status"] == "failed" and a["can_retry"]  # still retryable
    view = env["user"].get(f"/api/campaigns/{cid}").json()
    assert view["latest_message"]["text"] == "The post is private"
    assert view["timeline"][-1]["status"] == "message" and view["timeline"][-1]["by"] == "Admin"
    assert any(n["body"] == "The post is private" for n in env["user"].get("/api/notifications").json()["items"])
    assert (["wuser@example.com"], ) == tuple(to for to, s in env["emails"] if "Message about" in s)
    # no longer the headline once the campaign moves on
    env["admin"].post(f"/api/admin/campaigns/{cid}/retry", json={})
    assert env["user"].get(f"/api/campaigns/{cid}").json()["latest_message"] is None


def test_owner_deletes_campaign(env):
    cid = approved_campaign(env)
    url = f"/api/campaigns/{cid}"
    env["admin"].post(f"/api/admin/campaigns/{cid}/start", json={"when": "now"})
    assert not env["user"].get(url).json()["can_delete"]
    assert env["user"].delete(url).status_code == 409           # scheduled
    env["worker"].tick()
    assert env["admin"].delete(url).status_code == 404          # not the owner
    assert env["user"].get(url).json()["can_delete"]
    run_id = env["db"].query(AutomationRun).filter(AutomationRun.campaign_id == cid).one().id
    assert env["user"].delete(url).status_code == 200
    assert env["user"].get(url).status_code == 404
    assert cid not in [c["id"] for c in env["user"].get("/api/campaigns").json()]
    env["db"].expire_all()
    assert env["db"].get(AutomationRun, run_id).campaign_id is None  # history stays for the statistics
    assert not any("deleted" in s for _, s in env["emails"])    # a completed one isn't news


def test_deleting_an_open_campaign_tells_admins(env):
    cid = approved_campaign(env)
    assert env["user"].delete(f"/api/campaigns/{cid}").status_code == 200
    assert any("Campaign deleted" in s and "wadmin@example.com" in to for to, s in env["emails"])
