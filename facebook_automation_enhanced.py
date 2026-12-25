# facebook_automation_enhanced.py
import subprocess
import time
import random
import re
import logging
from typing import Dict, List, Optional, Tuple
from datetime import datetime, timedelta
from sqlalchemy.orm import Session
from database import get_session
from models import Device, Comment, CommentLog, AutomationRun
import os
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


class EnhancedFacebookCommentBot:
    def __init__(self, db_session: Optional[Session] = None):
        self.adb_path = os.getenv("ADB_PATH", "adb")
        self.facebook_package = os.getenv("FACEBOOK_PACKAGE", "com.facebook.katana")
        self.db = db_session or get_session()
        self.current_run_id = None
        self.is_running = False
        self.device_cache = {}

        # Configuration from environment
        self.page_load_timeout = int(os.getenv("PAGE_LOAD_TIMEOUT", 15))
        self.max_retry_attempts = int(os.getenv("MAX_RETRY_ATTEMPTS", 3))
        self.comment_delay_min = int(os.getenv("COMMENT_DELAY_MIN", 30))
        self.comment_delay_max = int(os.getenv("COMMENT_DELAY_MAX", 60))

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
        """Check if device is ready"""
        try:
            stdout, _, success = self.run_adb_command(device_ip, ["shell", "echo", "ready"])
            return success and "ready" in stdout
        except Exception as e:
            logger.error(f"Device {device_ip} not ready: {e}")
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

    def dismiss_interstitials(self, device: str, max_rounds: int = 4) -> None:
        """Dismiss FB blocking dialogs (e.g. 'Add mobile number' -> Skip, 'Not now', etc.)"""
        for _ in range(max_rounds):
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

            # Use intent flags for direct navigation
            cmd = [
                "shell", "am", "start",
                "-a", "android.intent.action.VIEW",
                "-f", "0x10000000", "-f", "0x00008000",
                "-d", url
            ]
            self.run_adb_command(device, cmd)

            time.sleep(self.page_load_timeout)
            return True
        except Exception as e:
            logger.error(f"Failed to navigate to post on {device}: {e}")
            return False

    def post_comment(self, device: str, comment: str, url: str) -> Tuple[bool, str]:
        """Execute the complete comment posting process. Returns (success, error_message)."""
        try:
            logger.info(f"Posting comment on {device}")

            # ADB 'input text' cannot type non-ASCII (Bangla etc.) characters
            if not self.text_is_ascii(comment):
                return False, "Comment contains non-ASCII characters (ADB input text only supports English)"

            # Check Facebook app is installed
            if not self.app_installed(device, self.facebook_package):
                return False, "Facebook app not installed on device"

            # Launch Facebook
            if not self.launch_facebook(device):
                return False, "Failed to launch Facebook"

            # Dismiss blocking dialogs (add mobile number, etc.)
            self.dismiss_interstitials(device)

            # Check login state
            if self.is_logged_out(device):
                return False, "Facebook not logged in on device"

            # Navigate to post
            if not self.navigate_to_post(device, url):
                return False, "Failed to navigate to post"

            # Wait for the post to load and find the comment box
            box = None
            retried_link = False
            for attempt in range(8):
                # Login screen may appear after navigation too
                if self.is_logged_out(device):
                    return False, "Facebook not logged in on device"

                # Interstitial dialogs may appear at any point
                self.dismiss_interstitials(device)

                box = self.find_text(device, [
                    "Write a comment...", "Write a comment", "Write a public comment",
                    "Add a comment...", "Add a comment", "Comment as", "Leave a comment"
                ])
                if box:
                    break

                # Deep link stuck on loading screen -> go back and retry the link once
                act = self.get_current_activity(device)
                if "deeplink" in act.lower() and not retried_link:
                    logger.info(f"Deep link stuck on {device}, going back and retrying")
                    self.run_adb_command(device, ["shell", "input", "keyevent", "4"])
                    time.sleep(3)
                    self.navigate_to_post(device, url)
                    retried_link = True

                logger.info(f"Comment box not visible yet on {device} (attempt {attempt + 1}/8)")
                time.sleep(5)

            if not box:
                return False, "Post did not load (comment box not found)"

            # Tap the comment box to focus it
            self.run_adb_command(device, ["shell", "input", "tap", str(box[0]), str(box[1])])
            time.sleep(1.5)

            # Type the comment (spaces must be %s for adb input text)
            spaced_comment = comment.replace(" ", "%s")
            self.run_adb_command(device, ["shell", "input", "text", spaced_comment])
            time.sleep(2)

            # Submit with Enter key (posts the comment in FB comment box)
            self.run_adb_command(device, ["shell", "input", "keyevent", "66"])
            time.sleep(3)

            # Fallback: click Send/Post if Enter didn't submit
            send = self.find_text(device, ["Send", "Post", "Publish"])
            if send:
                self.run_adb_command(device, ["shell", "input", "tap", str(send[0]), str(send[1])])
                time.sleep(2)

            time.sleep(5)
            return True, ""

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

        return results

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