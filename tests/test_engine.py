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


# ---- liked state from the icon colour, and the News Feed check ----

from PIL import Image, ImageDraw  # noqa: E402

from app.automation.engine import like_icon_is_blue  # noqa: E402

BUTTON = (40, 100, 200, 160)


def screen(icon_colour):
    img = Image.new("RGB", (400, 300), "white")
    d = ImageDraw.Draw(img)
    d.rectangle((60, 110, 100, 150), fill=icon_colour)      # the thumb icon inside the button
    d.text((120, 120), "12", fill=(101, 103, 107))           # like count, grey text
    return img


def test_blue_icon_means_liked():
    assert like_icon_is_blue(screen((8, 102, 255)), BUTTON) is True


def test_grey_icon_means_not_liked():
    assert like_icon_is_blue(screen((101, 103, 107)), BUTTON) is False


def test_bounds_outside_the_screen_cannot_tell():
    assert like_icon_is_blue(screen((8, 102, 255)), (500, 500, 600, 600)) is None


def node(text="", desc=""):
    return {"text": text, "desc": desc, "selected": False, "center": (0, 0), "bounds": (0, 0, 1, 1)}


def test_news_feed_is_recognised():
    feed = [node(desc="Create story"), node(text="What's on your mind?"), node(desc="Like button. Double tap")]
    post = [node(desc="Like button. Double tap"), node(text="Write a comment…"), node(desc="Share button.")]
    assert EnhancedFacebookCommentBot.is_feed(feed)
    assert not EnhancedFacebookCommentBot.is_feed(post)


def test_already_liked_post_is_not_tapped():
    bot = EnhancedFacebookCommentBot()
    taps = []
    nodes = [node(desc="Like button. Double tap and hold to react"), node(desc="Share button. Double tap to share")]
    bot.find_action_bar = lambda d, u: nodes
    bot.like_is_active = lambda d, b: True
    bot.tap = lambda d, xy: taps.append(xy)
    assert bot.like_post("dev", "url") == (True, "Already liked")
    assert taps == []


def test_like_that_does_not_turn_blue_is_a_failure(monkeypatch):
    bot = EnhancedFacebookCommentBot()
    nodes = [node(desc="Like button. Double tap and hold to react"), node(desc="Share button. Double tap to share")]
    bot.find_action_bar = lambda d, u: nodes
    bot.dump_nodes = lambda d: nodes
    bot.like_is_active = lambda d, b: False
    bot.tap = lambda d, xy: None
    monkeypatch.setattr("app.automation.engine.time.sleep", lambda s: None)
    ok, msg = bot.like_post("dev", "url")
    assert not ok and "did not turn blue" in msg

# ---- Like button partly hidden behind the comment box (seen on a 1440x2960 phone) ----

GREY, PRESSED = "Like button. Double tap and hold to react.", "Like button, pressed. Double tap and hold to change reaction."
CUT, FULL = (2462, 2503), (1258, 1412)


def post_screen(desc, y):
    def n(d, x1, x2, y1=y[0], y2=y[1]):
        return {"text": "", "desc": d, "selected": False, "center": ((x1 + x2) // 2, (y1 + y2) // 2), "bounds": (x1, y1, x2, y2)}
    return [n("", 0, 1440, 0, 2960), n(desc, 0, 201), n("Share button. Double tap to share the post.", 402, 603)]


def like_bot(monkeypatch, screens, blue=False):
    """screens: what each UI dump shows, the last one repeats"""
    bot = EnhancedFacebookCommentBot()
    log = {"taps": [], "swipes": 0}
    screens = list(screens)
    bot.dump_nodes = lambda d: screens.pop(0) if len(screens) > 1 else screens[0]
    bot.find_action_bar = lambda d, u: bot.dump_nodes(d)
    bot.like_is_active = lambda d, b: blue
    bot.tap = lambda d, xy: log["taps"].append(xy)
    bot.run_adb_command = lambda d, cmd: log.__setitem__("swipes", log["swipes"] + ("swipe" in cmd)) or ("", "", True)
    monkeypatch.setattr("app.automation.engine.time.sleep", lambda s: None)
    return bot, log


def test_pressed_label_means_liked_even_when_the_icon_is_hidden(monkeypatch):
    bot, log = like_bot(monkeypatch, [post_screen(PRESSED, CUT)])
    assert bot.like_post("dev", "url") == (True, "Already liked")
    assert log == {"taps": [], "swipes": 0}   # a tap here would have removed the like


def test_hidden_button_is_scrolled_into_view_before_tapping(monkeypatch):
    bot, log = like_bot(monkeypatch, [post_screen(GREY, CUT), post_screen(GREY, FULL), post_screen(PRESSED, FULL)])
    assert bot.like_post("dev", "url") == (True, "")
    assert log["swipes"] == 1 and log["taps"] == [(100, 1335)]


def test_button_that_stays_hidden_is_not_tapped(monkeypatch):
    bot, log = like_bot(monkeypatch, [post_screen(GREY, CUT)])
    ok, msg = bot.like_post("dev", "url")
    assert not ok and "partly hidden" in msg and log["taps"] == []


def test_like_that_shows_late_is_a_success_with_one_tap(monkeypatch):
    bot, log = like_bot(monkeypatch, [post_screen(GREY, FULL)] * 3 + [post_screen(PRESSED, FULL)])
    assert bot.like_post("dev", "url") == (True, "")
    assert len(log["taps"]) == 1
