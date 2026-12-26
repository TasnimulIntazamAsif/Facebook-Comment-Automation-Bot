# app/automation/engine.py
import subprocess
import time
import random
import re
import logging
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
import base64
import io
from app.config import BASE_DIR, get_settings
from app.database import get_session
from app.models import Device, Comment, CommentLog, AutomationRun, PostAction

logger = logging.getLogger(__name__)

ACTION_ORDER = ["like", "comment", "share"]
# ADBKeyBoard (github.com/senzhk/ADBKeyBoard) types Unicode text (Bangla, emoji)
# that 'adb shell input text' cannot. It is only switched on while typing.
ADB_KEYBOARD_PACKAGE = "com.android.adbkeyboard"
ADB_KEYBOARD_IME = "com.android.adbkeyboard/.AdbIME"
ADB_KEYBOARD_APK = BASE_DIR / "tools" / "ADBKeyboard.apk"
SHELL_SPECIAL_CHARS = "\\\"'`$&|;<>()*~"

# Seen on the News Feed but not on a single post's page. The feed also has Like buttons,
# so a "post loaded" check must make sure we are not on the feed.
FEED_MARKERS = ["what's on your mind", "create story", "home, tab"]
# Share of strongly blue pixels in the Like icon above which the post counts as liked
LIKED_BLUE_RATIO = 0.05
# A Like button lower than this share of the screen width is partly hidden (a full one is about 0.1)
MIN_BUTTON_HEIGHT = 0.06
# How many times to look for the change after tapping Like
LIKE_CHECKS = 4

COMMENT_BOX_TEXTS = [
    "Write a comment", "Write a public comment", "Add a comment",
    "Comment as", "Leave a comment"
]


class EnhancedFacebookCommentBot:
    def __init__(self):
        settings = get_settings()
        self.adb_path = settings.adb_path
        self.facebook_package = settings.facebook_package
        self.current_run_id = None
        self.is_running = False
        self.stop_requested = False
        self.scheduled_start: Optional[datetime] = None
        self.device_cache = {}

        self.page_load_timeout = settings.page_load_timeout
        self.max_retry_attempts = settings.max_retry_attempts
        self.comment_delay_min = settings.comment_delay_min
        self.comment_delay_max = settings.comment_delay_max

    def run_adb_command(self, device: str, command_list: list) -> Tuple[str, str, bool]:
        """Execute ADB command with retry logic"""
        try:
            full_cmd = [self.adb_path, '-s', device] + command_list
            result = subprocess.run(full_cmd, capture_output=True, timeout=30)
            stdout = result.stdout.decode('utf-8', errors='ignore')
            stderr = result.stderr.decode('utf-8', errors='ignore')
            return stdout, stderr, result.returncode == 0
        except Exception as e:
            logger.error(f"ADB command failed for {device}: {e}")
            return "", str(e), False

    def get_active_devices(self) -> List[Device]:
        """Get all active devices from database"""
        session = get_session()
        try:
            return session.query(Device).filter(Device.status == 'active').all()
        finally:
            session.close()

    def register_device(self, device_ip: str, db: Optional[Session] = None) -> Device:
        """Register or update device in database (fresh session if none given)"""
        own_session = db is None
        session = db or get_session()
        try:
            device = session.query(Device).filter(Device.device_ip == device_ip).first()
            if not device:
                device = Device(
                    device_ip=device_ip,
                    device_name=f"Device_{device_ip.replace('.', '_')}",
                    status='active'
                )
                session.add(device)
                session.commit()
                session.refresh(device)
            return device
        finally:
            if own_session:
                session.close()

    def check_device_ready(self, device_ip: str) -> bool:
        """Check if device is ready. Network devices (ip:port) are reconnected once if needed,
        e.g. after a PC restart or in a fresh Docker container."""
        try:
            stdout, _, success = self.run_adb_command(device_ip, ["shell", "echo", "ready"])
            if success and "ready" in stdout:
                return True
            if ":" in device_ip and self.connect_device(device_ip):
                stdout, _, success = self.run_adb_command(device_ip, ["shell", "echo", "ready"])
                return success and "ready" in stdout
            return False
        except Exception as e:
            logger.error(f"Device {device_ip} not ready: {e}")
            return False

    def connect_device(self, device_ip: str) -> bool:
        """`adb connect ip:port` for a phone using ADB over Wi-Fi"""
        try:
            result = subprocess.run([self.adb_path, "connect", device_ip], capture_output=True, timeout=20)
            out = (result.stdout + result.stderr).decode("utf-8", errors="ignore").lower()
            ok = "connected to" in out and "unable" not in out and "failed" not in out
            logger.info(f"adb connect {device_ip}: {'ok' if ok else out.strip()}")
            return ok
        except Exception as e:
            logger.warning(f"adb connect {device_ip} failed: {e}")
            return False

    def get_ui_coordinates(self, device: str, target_text: str) -> Optional[Tuple[int, int]]:
        """Get UI element coordinates using uiautomator"""
        try:
            self.run_adb_command(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
            stdout, _, success = self.run_adb_command(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])

            if not success or not stdout:
                return None

            # Try exact match first, then partial match
            patterns = [
                rf'text="{target_text}".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',
                rf'text=".*{target_text}.*?".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"'
            ]

            for pattern in patterns:
                match = re.search(pattern, stdout, re.IGNORECASE)
                if match:
                    x1, y1, x2, y2 = map(int, match.groups())
                    return int((x1 + x2) / 2), int((y1 + y2) / 2)

            return None
        except Exception as e:
            logger.error(f"UI dump error for {device}: {e}")
            return None

    def find_text(self, device: str, target_texts: List[str]) -> Optional[Tuple[int, int]]:
        """Find first UI element whose text matches any of target_texts"""
        try:
            self.run_adb_command(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
            stdout, _, success = self.run_adb_command(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])

            if not success or not stdout:
                return None

            for target_text in target_texts:
                patterns = [
                    rf'text="{re.escape(target_text)}".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"',
                    rf'text=".*?{re.escape(target_text)}.*?".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"'
                ]
                for pattern in patterns:
                    match = re.search(pattern, stdout, re.IGNORECASE)
                    if match:
                        x1, y1, x2, y2 = map(int, match.groups())
                        return int((x1 + x2) / 2), int((y1 + y2) / 2)
            return None
        except Exception as e:
            logger.error(f"find_text error for {device}: {e}")
            return None

    def get_screen_size(self, device: str) -> Tuple[int, int]:
        """Get device screen size in pixels (width, height)"""
        stdout, _, success = self.run_adb_command(device, ["shell", "wm", "size"])
        if success:
            match = re.search(r"(\d+)x(\d+)", stdout)
            if match:
                return int(match.group(1)), int(match.group(2))
        return 1080, 2400

    def text_is_ascii(self, text: str) -> bool:
        """ADB 'input text' only supports ASCII characters"""
        return all(ord(ch) < 128 for ch in text)

    def keyboard_installed(self, device: str) -> bool:
        """Is ADBKeyBoard (needed for Bangla / emoji text) installed on the device"""
        return self.app_installed(device, ADB_KEYBOARD_PACKAGE)

    def install_keyboard(self, device: str) -> Tuple[bool, str]:
        """Install ADBKeyBoard from tools/ADBKeyboard.apk"""
        if not ADB_KEYBOARD_APK.exists():
            return False, f"APK not found: {ADB_KEYBOARD_APK}"
        try:
            result = subprocess.run(
                [self.adb_path, "-s", device, "install", "-r", str(ADB_KEYBOARD_APK)],
                capture_output=True, timeout=180
            )
            out = (result.stdout + result.stderr).decode("utf-8", errors="ignore").strip()
            ok = "Success" in out and self.keyboard_installed(device)
            return ok, "" if ok else (out.splitlines()[-1] if out else "Install failed")
        except Exception as e:
            return False, str(e)

    def type_text(self, device: str, text: str) -> Tuple[bool, str]:
        """
        Type text into the focused field. English goes through 'input text';
        anything else (Bangla, emoji) through ADBKeyBoard, after which the
        previous keyboard is restored.
        """
        has_keyboard = self.keyboard_installed(device)
        if self.text_is_ascii(text):
            # Shell-special characters get mangled by 'input text' - prefer the keyboard for those
            if not has_keyboard or not any(c in text for c in SHELL_SPECIAL_CHARS):
                self.run_adb_command(device, ["shell", "input", "text", text.replace(" ", "%s")])
                return True, ""

        if not has_keyboard:
            return False, "Bangla keyboard (ADBKeyBoard) not installed on device"
        previous, _, _ = self.run_adb_command(device, ["shell", "settings", "get", "secure", "default_input_method"])
        previous = previous.strip()
        try:
            self.run_adb_command(device, ["shell", "ime", "enable", ADB_KEYBOARD_IME])
            self.run_adb_command(device, ["shell", "ime", "set", ADB_KEYBOARD_IME])
            time.sleep(1.5)
            msg = base64.b64encode(text.encode("utf-8")).decode("ascii")
            out, _, _ = self.run_adb_command(device, ["shell", "am", "broadcast", "-a", "ADB_INPUT_B64", "--es", "msg", msg])
            time.sleep(1.5)
            if "result=0" not in out and "Broadcast completed" not in out:
                return False, "Could not send text to ADBKeyBoard"
            return True, ""
        finally:
            if previous and previous != "null" and previous != ADB_KEYBOARD_IME:
                self.run_adb_command(device, ["shell", "ime", "set", previous])

    def dismiss_interstitials(self, device: str, max_rounds: int = 4) -> None:
        """Dismiss FB blocking dialogs (e.g. 'Add mobile number' -> Skip, 'Not now', etc.)"""
        for _ in range(max_rounds):
            # Android permission prompts (e.g. "Allow Facebook to send you notifications?")
            if "permissioncontroller" in self.get_current_activity(device).lower():
                deny = self.find_node(self.dump_nodes(device), ["Don", "Deny"])
                if deny:
                    logger.info(f"Declining permission prompt on {device}")
                    self.tap(device, deny["center"])
                    time.sleep(2)
                    continue
            btn = self.find_text(device, ["Skip", "Not now", "Later", "Dismiss", "Got it"])
            if btn:
                logger.info(f"Dismissing interstitial dialog on {device}")
                self.run_adb_command(device, ["shell", "input", "tap", str(btn[0]), str(btn[1])])
                time.sleep(3)
            else:
                break

    def app_installed(self, device: str, package: str) -> bool:
        """Check if an app package is installed on the device"""
        stdout, _, success = self.run_adb_command(device, ["shell", "pm", "list", "packages", package])
        return success and package in stdout

    def get_current_activity(self, device: str) -> str:
        """Get the currently focused activity name"""
        stdout, _, success = self.run_adb_command(device, ["shell", "dumpsys", "window"])
        if success:
            match = re.search(r"mCurrentFocus=.*?\s([\w.]+)/([\w.]+)", stdout)
            if match:
                return f"{match.group(1)}/{match.group(2)}"
        return ""

    def get_ui_texts(self, device: str) -> List[str]:
        """Dump UI and return all visible texts"""
        try:
            self.run_adb_command(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
            stdout, _, success = self.run_adb_command(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])
            if not success or not stdout:
                return []
            return re.findall(r'text="([^"]*)"', stdout)
        except Exception as e:
            logger.error(f"get_ui_texts error for {device}: {e}")
            return []

    def is_logged_out(self, device: str) -> bool:
        """
        Detect Facebook login state using screen texts (activity names are
        unreliable - FB's main feed activity is named LoginActivity).
        """
        act = self.get_current_activity(device).lower()
        # Reliable logged-out activity names
        if "loggedout" in act or "signincredential" in act:
            return True

        texts = " ".join(self.get_ui_texts(device)).lower()

        # Logged-in indicators (feed)
        logged_in_hints = ["what's on your mind", "create story", "whats on your mind"]
        for hint in logged_in_hints:
            if hint in texts:
                return False

        # Logged-out indicators (login form / google password chooser)
        logged_out_hints = [
            "email or phone", "mobile number or email", "forgot password",
            "create new account", "choose a saved password", "sign-in options",
            "log in"
        ]
        for hint in logged_out_hints:
            if hint in texts:
                return True

        return False

    def click_element(self, device: str, text: str, fallback_coords: Tuple[int, int] = (540, 2150)) -> bool:
        """Click UI element by text or fallback to coordinates"""
        coords = self.get_ui_coordinates(device, text)
        if coords:
            x, y = coords
            logger.info(f"Clicking '{text}' at ({x}, {y}) on {device}")
        else:
            x, y = fallback_coords
            logger.warning(f"Using fallback coordinates ({x}, {y}) for {device}")

        # Double tap for reliability
        for _ in range(2):
            self.run_adb_command(device, ["shell", "input", "tap", str(x), str(y)])
            time.sleep(0.3)
        return True

    def launch_facebook(self, device: str) -> bool:
        """Launch Facebook app with force stop"""
        try:
            logger.info(f"Launching Facebook on {device}")

            # Wake up screen and dismiss keyguard (devices may be locked)
            self.run_adb_command(device, ["shell", "input", "keyevent", "224"])  # KEYCODE_WAKEUP
            self.run_adb_command(device, ["shell", "wm", "dismiss-keyguard"])
            time.sleep(1)

            self.run_adb_command(device, ["shell", "am", "force-stop", self.facebook_package])
            time.sleep(1.5)

            self.run_adb_command(device, [
                "shell", "monkey", "-p", self.facebook_package,
                "-c", "android.intent.category.LAUNCHER", "1"
            ])

            time.sleep(6)
            return True
        except Exception as e:
            logger.error(f"Failed to launch Facebook on {device}: {e}")
            return False

    def navigate_to_post(self, device: str, url: str) -> bool:
        """Navigate to specific post URL"""
        try:
            logger.info(f"Navigating to post on {device}")

            self.send_link(device, url)

            time.sleep(self.page_load_timeout)
            return True
        except Exception as e:
            logger.error(f"Failed to navigate to post on {device}: {e}")
            return False

    def post_comment(self, device: str, comment: str, url: str) -> Tuple[bool, str]:
        """Execute the complete comment posting process. Returns (success, error_message)."""
        try:
            logger.info(f"Posting comment on {device}")
            ok, err = self.open_post(device, url)
            if not ok:
                return False, err
            return self.comment_on_post(device, url, comment)
        except Exception as e:
            logger.error(f"Error posting comment on {device}: {e}")
            return False, str(e)

    def process_comment(self, comment_data: Dict) -> Dict:
        """Process a single comment with retry logic"""
        device_ip = comment_data['device_ip']
        comment_text = comment_data['comment_text']
        post_url = comment_data['post_url']

        result = {
            'success': False,
            'device': device_ip,
            'comment': comment_text,
            'error': None
        }

        # Check device readiness
        if not self.check_device_ready(device_ip):
            result['error'] = "Device not ready"
            return result

        # Attempt comment posting with retries
        for attempt in range(self.max_retry_attempts):
            try:
                ok, err = self.post_comment(device_ip, comment_text, post_url)
                if ok:
                    result['success'] = True
                    break
                else:
                    result['error'] = err or f"Attempt {attempt + 1} failed"
                    logger.warning(f"Comment attempt {attempt + 1} failed on {device_ip}: {err}")
                    time.sleep(5 * (attempt + 1))  # Progressive delay
            except Exception as e:
                result['error'] = str(e)
                logger.error(f"Attempt {attempt + 1} error on {device_ip}: {e}")

        return result

    def run_batch_comments(
            self,
            comments: Dict[str, str],
            post_url: str,
            delay_min: Optional[int] = None,
            delay_max: Optional[int] = None
    ) -> Dict:
        """Run batch of comments for multiple devices"""
        results = {
            'total': len(comments),
            'successful': 0,
            'failed': 0,
            'results': []
        }

        # Optional per-run delay overrides (fall back to env config)
        run_delay_min = delay_min if delay_min is not None else self.comment_delay_min
        run_delay_max = delay_max if delay_max is not None else self.comment_delay_max
        run_delay_max = max(run_delay_min, run_delay_max)

        # Use a dedicated DB session for this run (never share with API requests)
        db = get_session()

        # Start automation run
        run = AutomationRun(status='running')
        db.add(run)
        db.commit()
        self.current_run_id = run.id
        self.is_running = True

        try:
            for device_ip, comment_text in comments.items():
                if self.stop_requested:
                    logger.info("Stop requested, ending batch early")
                    break
                try:
                    # Check if device exists, create if not
                    device = db.query(Device).filter(Device.device_ip == device_ip).first()
                    if not device:
                        device = self.register_device(device_ip, db)

                    # Create comment record
                    comment = Comment(
                        device_id=device.id,
                        comment_text=comment_text,
                        post_url=post_url,
                        status='processing'
                    )
                    db.add(comment)
                    db.commit()

                    # Process comment
                    start_time = datetime.now()
                    result = self.process_comment({
                        'device_ip': device_ip,
                        'comment_text': comment_text,
                        'post_url': post_url
                    })
                    end_time = datetime.now()

                    # Update comment record
                    if result['success']:
                        comment.status = 'success'
                        comment.posted_at = datetime.now()
                        results['successful'] += 1
                    else:
                        comment.status = 'failed'
                        comment.error_message = result.get('error', 'Unknown error')
                        results['failed'] += 1

                    comment.attempt_count += 1

                    # Create log entry
                    log = CommentLog(
                        comment_id=comment.id,
                        device_id=device.id,
                        status=comment.status,
                        error_message=comment.error_message,
                        response_time=int((end_time - start_time).total_seconds() * 1000)
                    )
                    db.add(log)
                    db.commit()

                    results['results'].append({
                        'device': device_ip,
                        'success': result['success'],
                        'error': result.get('error')
                    })

                    # Delay between comments
                    delay = random.uniform(run_delay_min, run_delay_max)
                    logger.info(f"Waiting {delay:.1f} seconds before next comment")
                    time.sleep(delay)

                except Exception as e:
                    logger.error(f"Error processing device {device_ip}: {e}")
                    results['failed'] += 1
                    results['results'].append({
                        'device': device_ip,
                        'success': False,
                        'error': str(e)
                    })

            # Update run record
            run.status = 'completed'
            run.end_time = datetime.now()
            run.total_comments = results['total']
            run.successful_comments = results['successful']
            run.failed_comments = results['failed']
            db.commit()

        except Exception as e:
            logger.error(f"Batch processing error: {e}")
            run.status = 'failed'
            db.commit()
        finally:
            db.close()
            self.is_running = False
            self.stop_requested = False

        return results

    # ==================== Like / Comment / Share ====================

    def dump_nodes(self, device: str) -> List[Dict]:
        """Dump UI and return nodes as dicts: text, desc, selected, center (x, y)"""
        self.run_adb_command(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
        stdout, _, success = self.run_adb_command(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])
        if not success or not stdout:
            return []
        nodes = []
        for raw in re.findall(r'<node [^>]*>', stdout):
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', raw))
            b = re.match(r'\[(\d+),(\d+)\]\[(\d+),(\d+)\]', attrs.get("bounds", ""))
            if not b:
                continue
            x1, y1, x2, y2 = map(int, b.groups())
            nodes.append({
                "text": attrs.get("text", ""),
                "desc": attrs.get("content-desc", ""),
                "selected": attrs.get("selected") == "true",
                "center": ((x1 + x2) // 2, (y1 + y2) // 2),
                "bounds": (x1, y1, x2, y2),
            })
        return nodes

    @staticmethod
    def find_node(nodes: List[Dict], prefixes: List[str], exact: bool = False) -> Optional[Dict]:
        """First node whose text or content-desc equals / starts with one of prefixes (case-insensitive)"""
        for prefix in prefixes:
            p = prefix.lower()
            for n in nodes:
                for value in (n["text"].lower(), n["desc"].lower()):
                    if value and (value == p if exact else value.startswith(p)):
                        return n
        return None

    def tap(self, device: str, xy: Tuple[int, int]) -> None:
        self.run_adb_command(device, ["shell", "input", "tap", str(xy[0]), str(xy[1])])

    def wait(self, seconds: float) -> bool:
        """Sleep in small steps so a stop request is honoured. Returns False if stopped."""
        end = time.time() + max(0.0, seconds)
        while time.time() < end:
            if self.stop_requested:
                return False
            time.sleep(min(1.0, end - time.time()))
        return not self.stop_requested

    def hide_keyboard(self, device: str) -> None:
        """Press Back only if the soft keyboard is showing (Back otherwise closes the post)"""
        stdout, _, _ = self.run_adb_command(device, ["shell", "dumpsys", "input_method"])
        if "mInputShown=true" in stdout:
            self.run_adb_command(device, ["shell", "input", "keyevent", "4"])
            time.sleep(1.5)

    def open_post(self, device: str, url: str) -> Tuple[bool, str]:
        """
        Cold-open the post: force-stop FB and send the link straight to its URI
        handler. (Launching the feed first makes FB swallow the link and stay on
        the feed; a generic VIEW intent can pop an 'Open with' chooser.)
        """
        if not self.app_installed(device, self.facebook_package):
            return False, "Facebook app not installed on device"
        self.run_adb_command(device, ["shell", "input", "keyevent", "224"])  # KEYCODE_WAKEUP
        self.run_adb_command(device, ["shell", "wm", "dismiss-keyguard"])

        # Some phones' Facebook ignores a plain https link and stays on the feed; the
        # fb://facewebmodal form opens the same post page, so it is tried next
        links = [url, f"fb://facewebmodal/f?href={url}", url]
        for attempt, link in enumerate(links):
            if self.stop_requested:
                return False, "Stopped"
            logger.info(f"Opening post on {device} (attempt {attempt + 1}/{len(links)})")
            self.run_adb_command(device, ["shell", "am", "force-stop", self.facebook_package])
            time.sleep(1.5)
            self.send_link(device, link)

            feed_seen = 0
            for _ in range(6):
                time.sleep(5)
                if self.stop_requested:
                    return False, "Stopped"
                self.dismiss_interstitials(device)
                nodes = self.dump_nodes(device)
                on_feed = self.is_feed(nodes)
                if not on_feed and self.find_node(nodes, COMMENT_BOX_TEXTS + ["like button", "share button"]):
                    return True, ""
                joined = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)
                if any(h in joined for h in ["email or phone", "mobile number or email", "forgot password",
                                             "create new account", "choose a saved password"]):
                    return False, "Facebook not logged in on device"
                if on_feed:
                    feed_seen += 1
                    if feed_seen >= 2:
                        logger.info(f"Link landed on the feed on {device}, retrying")
                        break
        return False, "Post did not load"

    def send_link(self, device: str, url: str) -> None:
        """Deliver a URL to Facebook's own link handler (no app chooser)"""
        stdout, stderr, _ = self.run_adb_command(device, [
            "shell", "am", "start", "-a", "android.intent.action.VIEW",
            "-n", f"{self.facebook_package}/com.facebook.katana.IntentUriHandler", "-d", url
        ])
        if "Error" in stdout or "Error" in stderr:
            # Handler missing on this FB version - fall back to a plain VIEW intent
            self.run_adb_command(device, [
                "shell", "am", "start", "-a", "android.intent.action.VIEW",
                "-p", self.facebook_package, "-d", url
            ])

    def find_action_bar(self, device: str, url: str) -> Optional[List[Dict]]:
        """Scroll the post until the Like/Share bar is visible; returns the UI nodes"""
        for reopen in range(2):
            for _ in range(8):
                nodes = self.dump_nodes(device)
                if self.is_feed(nodes):
                    logger.warning(f"{device} is showing the News Feed, not the post; reopening it")
                    break
                if self.find_node(nodes, ["like button", "share button"]):
                    return nodes
                xs = [n["bounds"][2] for n in nodes] or [1080]
                ys = [n["bounds"][3] for n in nodes] or [2400]
                w, h = max(xs), max(ys)
                self.run_adb_command(device, [
                    "shell", "input", "swipe",
                    str(w // 2), str(int(h * 0.75)), str(w // 2), str(int(h * 0.25)), "500"
                ])
                time.sleep(2)
            if reopen == 0:
                # Possibly scrolled into comments or left the post - open it again
                if not self.open_post(device, url)[0]:
                    return None
        return None

    def post_like_button(self, nodes: List[Dict]) -> Optional[Dict]:
        """The post's own Like button: the one on the same row as its Share button (not a comment's Like)"""
        share = self.find_node(nodes, ["share button"])
        row = [n for n in nodes if share and abs(n["center"][1] - share["center"][1]) < 60] or nodes
        return self.find_node(row, ["like button", "liked button", "unlike"])

    @staticmethod
    def says_liked(like: Dict) -> bool:
        """Newer Facebook versions say 'Like button, pressed' once liked. Older ones never say it,
        so False only means the icon colour has to decide."""
        desc = like["desc"].lower()
        return like["selected"] or desc.startswith(("like button, pressed", "liked", "unlike"))

    @staticmethod
    def is_cut_off(like: Dict, nodes: List[Dict]) -> bool:
        """Only a strip of the button shows (e.g. behind the comment box), so its colour can't be read"""
        x1, y1, x2, y2 = like["bounds"]
        return y2 - y1 < MIN_BUTTON_HEIGHT * max(n["bounds"][2] for n in nodes)

    def like_post(self, device: str, url: str) -> Tuple[bool, str]:
        nodes = self.find_action_bar(device, url)
        like = self.post_like_button(nodes or [])
        if not like:
            return False, "Like button not found"

        # Bring the whole button into view: a second tap on a liked post would unlike it,
        # so its state must be readable before tapping
        for _ in range(3):
            if self.says_liked(like) or not self.is_cut_off(like, nodes):
                break
            w, h = max(n["bounds"][2] for n in nodes), max(n["bounds"][3] for n in nodes)
            start, end = (0.6, 0.4) if like["center"][1] > h / 2 else (0.4, 0.6)
            self.run_adb_command(device, ["shell", "input", "swipe", str(w // 2), str(int(h * start)),
                                          str(w // 2), str(int(h * end)), "500"])
            time.sleep(2)
            nodes = self.dump_nodes(device)
            like = self.post_like_button(nodes)
            if not like:
                return False, "Like button not found after scrolling"

        if self.says_liked(like) or self.like_is_active(device, like["bounds"]):
            logger.info(f"Post already liked on {device}")
            return True, "Already liked"
        if self.is_cut_off(like, nodes):
            return False, "Like button is partly hidden, so it was not tapped"

        # Single tap only - a second tap would unlike
        self.tap(device, like["center"])
        readable = False
        for _ in range(LIKE_CHECKS):  # slow phones show the change late
            time.sleep(2.5)
            nodes = self.dump_nodes(device)
            after = self.post_like_button(nodes)
            if not after:
                continue
            if self.says_liked(after):
                return True, ""
            if self.is_cut_off(after, nodes):
                continue
            active = self.like_is_active(device, after["bounds"])
            if active:
                return True, ""
            readable = readable or active is False
        if readable:
            return False, "Tapped Like but it did not turn blue"
        return True, ""  # tapped, and nothing on screen says otherwise

    @staticmethod
    def is_feed(nodes: List[Dict]) -> bool:
        joined = " ".join((n["text"] + " " + n["desc"]).lower() for n in nodes)
        return any(m in joined for m in FEED_MARKERS)

    def screenshot(self, device: str):
        """PIL image of the device screen, or None"""
        try:
            from PIL import Image
            result = subprocess.run([self.adb_path, "-s", device, "exec-out", "screencap", "-p"],
                                    capture_output=True, timeout=30)
            if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
                return None
            return Image.open(io.BytesIO(result.stdout)).convert("RGB")
        except Exception as e:
            logger.warning(f"Screenshot of {device} failed: {e}")
            return None

    def like_is_active(self, device: str, bounds) -> Optional[bool]:
        """True if the Like icon is blue (liked), False if grey, None if it can't be told"""
        image = self.screenshot(device)
        return None if image is None else like_icon_is_blue(image, bounds)

    def comment_on_post(self, device: str, url: str, comment: str) -> Tuple[bool, str]:
        if not comment:
            return False, "No comment text for this device"
        if not self.text_is_ascii(comment) and not self.keyboard_installed(device):
            return False, "Bangla keyboard (ADBKeyBoard) not installed on device"
        nodes = self.dump_nodes(device)
        box = self.find_node(nodes, COMMENT_BOX_TEXTS)
        opened_sheet = False
        if not box:
            # Photo / gallery / video posts show no comment box until the Comment button is tapped
            button = self.find_node(nodes, ["Comment"], exact=True) or self.find_node(nodes, ["Comment,"])
            if not button:
                nodes = self.find_action_bar(device, url) or []
                button = self.find_node(nodes, ["Comment"], exact=True) or self.find_node(nodes, ["Comment,"])
            if button:
                self.tap(device, button["center"])
                time.sleep(4)
                box = self.find_node(self.dump_nodes(device), COMMENT_BOX_TEXTS)
                opened_sheet = True
        if not box:
            return False, "Comment box not found"
        self.tap(device, box["center"])
        time.sleep(1.5)
        typed, err = self.type_text(device, comment)
        if not typed:
            return False, err
        time.sleep(2)
        self.run_adb_command(device, ["shell", "input", "keyevent", "66"])
        time.sleep(3)
        send = self.find_node(self.dump_nodes(device), ["Send", "Post", "Publish"], exact=True)
        if send:
            self.tap(device, send["center"])
            time.sleep(2)
        time.sleep(3)
        self.hide_keyboard(device)
        if opened_sheet:
            # Close the comments sheet so a following like/share sees the post again
            self.run_adb_command(device, ["shell", "input", "keyevent", "4"])
            time.sleep(2)
        return True, ""

    def share_post(self, device: str, url: str, caption: Optional[str] = None) -> Tuple[bool, str]:
        """Share the post to the account's own feed via 'Share now'"""
        if caption and not self.text_is_ascii(caption) and not self.keyboard_installed(device):
            return False, "Bangla keyboard (ADBKeyBoard) not installed on device"
        nodes = self.find_action_bar(device, url)
        share = self.find_node(nodes or [], ["share button"])
        if not share:
            return False, "Share button not found"
        self.tap(device, share["center"])
        time.sleep(4)

        nodes = self.dump_nodes(device)
        if not self.find_node(nodes, ["Share now"], exact=True):
            return False, "Share sheet did not open"
        if caption:
            box = self.find_node(nodes, ["Say something"])
            if box:
                self.tap(device, box["center"])
                time.sleep(1.5)
                typed, err = self.type_text(device, caption)
                if not typed:
                    return False, err
                time.sleep(2)
            nodes = self.dump_nodes(device)
            if not self.find_node(nodes, ["Share now"], exact=True):
                self.hide_keyboard(device)
                nodes = self.dump_nodes(device)

        share_now = self.find_node(nodes, ["Share now"], exact=True)
        if not share_now:
            return False, "'Share now' button not found"
        self.tap(device, share_now["center"])
        time.sleep(5)
        return True, ""

    def run_post_actions(
            self,
            run_id: int,
            post_url: str,
            actions: List[str],
            devices: List[Dict],
            share_text: Optional[str] = None,
            action_delays: Optional[Dict[str, int]] = None,
            device_delay_min: Optional[int] = None,
            device_delay_max: Optional[int] = None,
            spread_minutes: Optional[float] = None,
            start_at: Optional[datetime] = None,
    ) -> None:
        """
        Perform the selected actions on every device, one device at a time.
        Per device the order is always like -> comment -> share, waiting
        action_delays[action] seconds before each one.
        """
        action_delays = action_delays or {}
        ordered = [a for a in ACTION_ORDER if a in actions]
        delay_min = device_delay_min if device_delay_min is not None else self.comment_delay_min
        delay_max = max(delay_min, device_delay_max if device_delay_max is not None else self.comment_delay_max)

        db = get_session()
        run = db.get(AutomationRun, run_id)
        ok_count = fail_count = 0
        try:
            # Wait for scheduled start
            if start_at and start_at > datetime.now():
                logger.info(f"Run {run_id} scheduled for {start_at}")
                if not self.wait((start_at - datetime.now()).total_seconds()):
                    run.status = 'stopped'
                    run.end_time = datetime.now()
                    db.query(PostAction).filter(PostAction.run_id == run_id).update(
                        {PostAction.status: 'skipped', PostAction.error_message: 'Stopped before start'})
                    db.commit()
                    return
            self.scheduled_start = None
            run.status = 'running'
            run.start_time = datetime.now()
            db.commit()

            run_started = time.time()
            spread_step = (spread_minutes * 60 / len(devices)) if spread_minutes else None

            for idx, item in enumerate(devices):
                if self.stop_requested:
                    break
                device_ip = item["device_ip"]

                # Gap between devices
                if idx > 0:
                    if spread_step:
                        gap = run_started + idx * spread_step - time.time()
                    else:
                        gap = random.uniform(delay_min, delay_max)
                    if gap > 0:
                        logger.info(f"Waiting {gap:.1f}s before next device")
                        if not self.wait(gap):
                            break

                records = {
                    r.action_type: r for r in db.query(PostAction).filter(
                        PostAction.run_id == run_id, PostAction.device_id == item["device_id"]
                    ).all()
                }

                def finish(rec: PostAction, success: bool, msg: str = "") -> None:
                    nonlocal ok_count, fail_count
                    rec.status = 'success' if success else 'failed'
                    rec.error_message = msg or None
                    rec.executed_at = datetime.now()
                    if success:
                        ok_count += 1
                    else:
                        fail_count += 1
                    db.commit()

                if not self.check_device_ready(device_ip):
                    for r in records.values():
                        finish(r, False, "Device not ready")
                    continue

                ok, err = False, ""
                for attempt in range(2):
                    ok, err = self.open_post(device_ip, post_url)
                    if ok or self.stop_requested:
                        break
                    logger.warning(f"Opening post failed on {device_ip}: {err}")
                if not ok:
                    for r in records.values():
                        finish(r, False, err)
                    continue

                for action in ordered:
                    rec = records.get(action)
                    if not rec:
                        continue
                    if not self.wait(action_delays.get(action, 0)):
                        break
                    logger.info(f"{action} on {device_ip}")
                    # Only the action actually being performed is 'processing', so an interrupted
                    # run shows exactly which action may have half-happened
                    rec.status = 'processing'
                    db.commit()
                    try:
                        if action == "like":
                            success, msg = self.like_post(device_ip, post_url)
                        elif action == "comment":
                            success, msg = self.comment_on_post(device_ip, post_url, rec.text or "")
                        else:
                            success, msg = self.share_post(device_ip, post_url, rec.text)
                    except Exception as e:
                        success, msg = False, str(e)
                    finish(rec, success, msg)

                device = db.get(Device, item["device_id"])
                device.last_active = datetime.now()
                db.commit()

            if self.stop_requested:
                db.query(PostAction).filter(
                    PostAction.run_id == run_id,
                    PostAction.status.in_(['pending', 'processing'])
                ).update({PostAction.status: 'skipped', PostAction.error_message: 'Stopped'},
                         synchronize_session=False)
            run.status = 'stopped' if self.stop_requested else 'completed'
            run.end_time = datetime.now()
            run.successful_comments = ok_count
            run.failed_comments = fail_count
            db.commit()
        except Exception as e:
            logger.error(f"Action run {run_id} error: {e}")
            db.rollback()
            run = db.get(AutomationRun, run_id)
            if run:
                run.status = 'failed'
                run.end_time = datetime.now()
                db.commit()
        finally:
            db.close()
            self.is_running = False
            self.stop_requested = False
            self.scheduled_start = None

    def get_automation_status(self) -> Dict:
        """Get current automation status"""
        session = get_session()
        try:
            devices = session.query(Device).filter(Device.status == 'active').count()
        finally:
            session.close()
        return {
            'is_running': self.is_running,
            'current_run_id': self.current_run_id,
            'devices_active': devices,
            'timestamp': datetime.now().isoformat()
        }


def like_icon_is_blue(image, bounds) -> Optional[bool]:
    """Look at the icon part (left 60%) of the Like button: Facebook paints it blue when liked"""
    x1, y1, x2, y2 = bounds
    w, h = image.size
    box = (max(0, x1), max(0, y1), min(w, x1 + int((x2 - x1) * 0.6)), min(h, y2))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    pixels = list(image.crop(box).getdata())
    blue = sum(1 for r, g, b in pixels if b > 180 and r < 90 and 60 < g < 170)
    return blue / len(pixels) > LIKED_BLUE_RATIO
