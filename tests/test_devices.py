# tests/test_devices.py - device groups (IP ranges), names and connecting
import json

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.auth.deps import require_admin
from app.services import devices as svc

A = [f"192.168.2.{n}:5555" for n in (73, 74)]
B = [f"192.168.5.{n}:5555" for n in (73, 80)]
GROUPS = [{"name": "Office A", "range": "192.168.2.0/24"}, {"name": "Office B", "range": "192.168.5.x"}]


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"devices": A, "default_post_url": "https://facebook.com/x"}), encoding="utf-8")
    monkeypatch.setattr(svc, "CONFIG_PATH", path)
    main.app.dependency_overrides[require_admin] = lambda: None
    c = TestClient(main.app)
    c.path = path
    yield c
    main.app.dependency_overrides.clear()


def save(client, devices, groups=None):
    body = {"devices": devices}
    if groups is not None:
        body["device_groups"] = groups
    return client.post("/api/admin/config/devices", json=body)


@pytest.mark.parametrize("text", ["192.168.2.0/24", "192.168.2.x", "192.168.2.0-255", "192.168.2.0-192.168.2.255"])
def test_range_formats(text):
    start, end = svc.parse_range(text)
    assert end - start == 255


@pytest.mark.parametrize("text", ["", "office", "192.168.2.50-10", "192.168.2.0/99", "192.168.2.300", "a-b"])
def test_bad_ranges_are_refused(text):
    with pytest.raises(ValueError):
        svc.parse_range(text)


def test_two_ranges_get_their_own_names_even_with_the_same_last_number(client):
    r = save(client, A + B, GROUPS)
    assert r.status_code == 200, r.text
    info = client.get("/api/admin/config").json()["device_info"]
    assert info[A[0]] == {"group": "Office A", "label": "Office A-73"}
    assert info[B[0]] == {"group": "Office B", "label": "Office B-73"}
    assert len({i["label"] for i in info.values()}) == 4


@pytest.mark.parametrize("groups, message", [
    ([GROUPS[0], {"name": "Other", "range": "192.168.2.50-60"}], "overlap"),
    ([GROUPS[0], {"name": "office a", "range": "192.168.9.x"}], "called"),
    ([{"name": " ", "range": "192.168.2.x"}], "name"),
    ([{"name": "X", "range": "nope"}], "not an IP range"),
])
def test_conflicting_groups_are_refused_and_nothing_is_saved(client, groups, message):
    before = client.path.read_text(encoding="utf-8")
    r = save(client, A + B, groups)
    assert r.status_code == 400 and message in r.json()["detail"]
    assert client.path.read_text(encoding="utf-8") == before


def test_saving_only_devices_keeps_groups_and_other_settings(client):
    save(client, A, GROUPS)
    assert save(client, A + A + [" "] + B).json()["devices"] == A + B  # duplicates and blanks dropped
    cfg = json.loads(client.path.read_text(encoding="utf-8"))
    assert cfg["device_groups"] == GROUPS and cfg["default_post_url"] == "https://facebook.com/x"


def test_config_without_groups_still_works(client):
    cfg = client.get("/api/admin/config").json()
    assert cfg["device_groups"] == [] and cfg["device_info"][A[0]] == {"group": None, "label": A[0]}


def test_wide_range_and_odd_port_keep_labels_unique():
    cfg = {"devices": ["10.0.1.5:5555", "10.0.2.5:5555", "10.0.2.5:5556"], "device_groups": [{"name": "W", "range": "10.0.0.0/16"}]}
    assert [i["label"] for i in svc.device_info(cfg).values()] == ["W-1.5", "W-2.5", "W-2.5:5556"]


def test_connect_all_uses_only_the_configured_phones(client, monkeypatch):
    class Bot:
        def connect_device(self, serial):
            return serial != A[1]
    monkeypatch.setattr(main, "bot", Bot())
    assert client.post("/api/admin/adb/connect").json() == {
        "devices": [{"serial": A[0], "connected": True}, {"serial": A[1], "connected": False}]}


def test_connect_needs_an_admin():
    assert TestClient(main.app).post("/api/admin/adb/connect").status_code == 401
