# tests/test_engine.py
"""Engine logic that doesn't need a phone (ADB calls are faked)."""
from app.automation.engine import EnhancedFacebookCommentBot


def fake_bot(answers, connect_ok=True):
    bot = EnhancedFacebookCommentBot()
    calls = {"shell": 0, "connect": 0}

    def run_adb_command(device, cmd):
        calls["shell"] += 1
        return answers.pop(0)

    def connect_device(device):
        calls["connect"] += 1
        return connect_ok

    bot.run_adb_command = run_adb_command
    bot.connect_device = connect_device
    return bot, calls


def test_ready_device_needs_no_reconnect():
    bot, calls = fake_bot([("ready\n", "", True)])
    assert bot.check_device_ready("192.168.2.10:5555")
    assert calls == {"shell": 1, "connect": 0}


def test_disconnected_network_device_is_reconnected_once():
    bot, calls = fake_bot([("", "device not found", False), ("ready\n", "", True)])
    assert bot.check_device_ready("192.168.2.10:5555")
    assert calls == {"shell": 2, "connect": 1}


def test_reconnect_that_fails_reports_not_ready():
    bot, calls = fake_bot([("", "device offline", False)], connect_ok=False)
    assert not bot.check_device_ready("192.168.2.10:5555")
    assert calls == {"shell": 1, "connect": 1}


def test_usb_device_is_not_reconnected():
    bot, calls = fake_bot([("", "device not found", False)])
    assert not bot.check_device_ready("R58M123ABC")   # USB serial: nothing to connect to
    assert calls["connect"] == 0
