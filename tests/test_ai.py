# tests/test_ai.py
"""AI rephrasing with faked provider responses (no real AI calls)."""
import json

import pytest
import requests
from fastapi.testclient import TestClient

from app.database import get_db
from app.limiter import limiter
from app.main import app
from app.models import AppSetting, UserRole, UserStatus
from app.services import ai
from app.services.secret_box import decrypt, encrypt, hint
from app.services.users import create_user

PW = "secret123"
KEY = "sk-test-1234567890abcdef"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


@pytest.fixture
def env(db, monkeypatch):
    app.dependency_overrides[get_db] = lambda: db
    limiter.enabled = False
    calls = []
    replies = {"next": None}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json})
        return replies["next"]

    monkeypatch.setattr(ai.requests, "post", fake_post)

    def make(email, role=UserRole.USER):
        create_user(db, email, email.split("@")[0], PW, role=role, status=UserStatus.ACTIVE)
        db.commit()
        c = TestClient(app)
        assert c.post("/auth/login", json={"email": email, "password": PW}).status_code == 200
        return c

    # start from no AI settings, whatever is in the real database
    db.query(AppSetting).filter(AppSetting.key.like("ai.%")).delete(synchronize_session=False)
    db.commit()
    yield {"db": db, "make": make, "calls": calls, "replies": replies}
    app.dependency_overrides.clear()
    limiter.enabled = True


def openai_reply(comments):
    return FakeResponse(200, {"choices": [{"message": {"content": json.dumps(comments, ensure_ascii=False)}}]})


def configure(admin, provider="openai", key=KEY, **extra):
    r = admin.put("/api/admin/ai/settings", json={"provider": provider, "api_key": key, **extra})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------- secrets ----------------

def test_secret_box_roundtrip_and_hint():
    token = encrypt(KEY)
    assert token != KEY and KEY not in token
    assert decrypt(token) == KEY
    assert decrypt("not-a-token") is None
    assert hint(KEY) == "sk-…cdef"


def test_key_is_stored_encrypted_and_never_returned(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    cfg = configure(admin)
    assert cfg["configured"] and cfg["has_key"] and cfg["key_hint"] == "sk-…cdef"
    assert cfg["model"] == "gpt-4o-mini"  # provider default
    stored = env["db"].get(AppSetting, "ai.api_key").value
    assert KEY not in stored and decrypt(stored) == KEY
    for res in (admin.get("/api/admin/ai/settings"), admin.get("/api/admin/audit?action=ai.")):
        assert KEY not in res.text


def test_saving_without_key_keeps_the_old_one_and_clear_removes_it(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    configure(admin)
    cfg = admin.put("/api/admin/ai/settings", json={"provider": "openai", "model": "gpt-4.1-mini"}).json()
    assert cfg["has_key"] and cfg["model"] == "gpt-4.1-mini"
    cfg = admin.put("/api/admin/ai/settings", json={"provider": "openai", "clear_key": True}).json()
    assert not cfg["has_key"] and not cfg["configured"]


def test_settings_validation(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    assert admin.put("/api/admin/ai/settings", json={"provider": "nope", "api_key": KEY}).status_code == 400
    assert admin.put("/api/admin/ai/settings", json={"provider": "custom", "api_key": KEY}).status_code == 400
    assert admin.put("/api/admin/ai/settings", json={"provider": "custom", "api_key": KEY,
                                                     "base_url": "ftp://x"}).status_code == 400


def test_ai_endpoints_are_admin_only(env):
    user = env["make"]("ai-user@example.com")
    assert user.get("/api/admin/ai/settings").status_code == 403
    assert user.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 1}).status_code == 403
    assert TestClient(app).post("/api/admin/ai/test").status_code == 401


# ---------------- rephrasing ----------------

def test_rephrase_with_openai(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    configure(admin)
    env["replies"]["next"] = openai_reply(["দারুণ অফার!", "অসাধারণ উদ্যোগ", "খুব ভালো লাগলো"])
    r = admin.post("/api/admin/ai/rephrase", json={"comments": ["দারুণ"], "count": 3, "instructions": "short"})
    assert r.status_code == 200 and r.json()["comments"] == ["দারুণ অফার!", "অসাধারণ উদ্যোগ", "খুব ভালো লাগলো"]
    call = env["calls"][0]
    assert call["url"] == "https://api.openai.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == f"Bearer {KEY}"
    assert call["json"]["model"] == "gpt-4o-mini"
    user_msg = call["json"]["messages"][1]["content"]
    assert "দারুণ" in user_msg and "exactly 3" in user_msg and "short" in user_msg


def test_rephrase_with_gemini_and_deepseek(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    configure(admin, provider="gemini")
    env["replies"]["next"] = FakeResponse(200, {"candidates": [{"content": {"parts": [{"text": '["A", "B"]'}]}}]})
    assert admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 2}).json()["comments"] == ["A", "B"]
    call = env["calls"][-1]
    assert call["url"].endswith("/models/gemini-2.5-flash:generateContent")
    assert call["headers"] == {"x-goog-api-key": KEY}     # key in a header, not in the URL
    assert KEY not in call["url"]

    configure(admin, provider="deepseek")
    env["replies"]["next"] = openai_reply(["C"])
    admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 1})
    assert env["calls"][-1]["url"] == "https://api.deepseek.com/chat/completions"


def test_not_configured_and_provider_errors_are_clear(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    r = admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 1})
    assert r.status_code == 400 and "not set up" in r.json()["detail"]

    configure(admin)
    env["replies"]["next"] = FakeResponse(401, {"error": {"message": "Incorrect API key provided"}})
    r = admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 1})
    assert r.status_code == 400 and "401" in r.json()["detail"] and "Incorrect API key" in r.json()["detail"]
    assert KEY not in r.text


def test_network_failure_is_reported_without_details(env, monkeypatch):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    configure(admin)

    def boom(*a, **k):
        raise requests.ConnectionError(f"failed with key {KEY}")
    monkeypatch.setattr(ai.requests, "post", boom)
    r = admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 1})
    assert r.status_code == 400 and "Could not reach" in r.json()["detail"] and KEY not in r.text


def test_short_answer_is_reused_to_fill_every_device(env):
    admin = env["make"]("ai-admin@example.com", UserRole.ADMIN)
    configure(admin)
    env["replies"]["next"] = openai_reply(["one", "two"])
    got = admin.post("/api/admin/ai/rephrase", json={"comments": ["x"], "count": 5}).json()["comments"]
    assert got == ["one", "two", "one", "two", "one"]


@pytest.mark.parametrize("text,expected", [
    ('["a", "b"]', ["a", "b"]),
    ('```json\n["a", "b"]\n```', ["a", "b"]),
    ('Here you go:\n["a","b","a"]', ["a", "b"]),          # duplicates dropped
    ('1. first\n2) second\n- third', ["first", "second", "third"]),
    ('"quoted"\n', ["quoted"]),
])
def test_parse_comments(text, expected):
    assert ai.parse_comments(text) == expected
