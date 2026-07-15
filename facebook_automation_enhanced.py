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
        return self.db.query(Device).filter(Device.status == 'active').all()

    def register_device(self, device_ip: str) -> Device:
        """Register or update device in database"""
        device = self.db.query(Device).filter(Device.device_ip == device_ip).first()
        if not device:
            device = Device(
                device_ip=device_ip,
                device_name=f"Device_{device_ip.replace('.', '_')}",
                status='active'
            )
            self.db.add(device)
            self.db.commit()
            self.db.refresh(device)
        return device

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

    def post_comment(self, device: str, comment: str, url: str) -> bool:
        """Execute the complete comment posting process"""
        try:
            logger.info(f"Posting comment on {device}")

            # Launch Facebook
            if not self.launch_facebook(device):
                return False

            # Navigate to post
            if not self.navigate_to_post(device, url):
                return False

            # Click comment box
            if not self.click_element(device, "Write a comment...", (540, 2150)):
                self.click_element(device, "Comment...", (540, 1800))

            time.sleep(1)

            # Type comment with spaces handling
            spaced_comment = comment.replace(" ", "%s")
            self.run_adb_command(device, ["shell", "input", "text", spaced_comment])
            time.sleep(2)

            # Click post button or press Enter
            if not self.click_element(device, "Send", (540, 2350)):
                if not self.click_element(device, "Post", (540, 2350)):
                    # Press Enter as fallback
                    for _ in range(3):
                        self.run_adb_command(device, ["shell", "input", "keyevent", "66"])
                        time.sleep(0.3)

            time.sleep(5)
            return True

        except Exception as e:
            logger.error(f"Error posting comment on {device}: {e}")
            return False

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
                if self.post_comment(device_ip, comment_text, post_url):
                    result['success'] = True
                    break
                else:
                    logger.warning(f"Comment attempt {attempt + 1} failed on {device_ip}")
                    time.sleep(5 * (attempt + 1))  # Progressive delay
            except Exception as e:
                result['error'] = str(e)
                logger.error(f"Attempt {attempt + 1} error on {device_ip}: {e}")

        return result

    def run_batch_comments(self, comments: Dict[str, str], post_url: str) -> Dict:
        """Run batch of comments for multiple devices"""
        results = {
            'total': len(comments),
            'successful': 0,
            'failed': 0,
            'results': []
        }

        # Start automation run
        run = AutomationRun(status='running')
        self.db.add(run)
        self.db.commit()
        self.current_run_id = run.id
        self.is_running = True

        try:
            for device_ip, comment_text in comments.items():
                try:
                    # Check if device exists, create if not
                    device = self.db.query(Device).filter(Device.device_ip == device_ip).first()
                    if not device:
                        device = self.register_device(device_ip)

                    # Create comment record
                    comment = Comment(
                        device_id=device.id,
                        comment_text=comment_text,
                        post_url=post_url,
                        status='processing'
                    )
                    self.db.add(comment)
                    self.db.commit()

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
                    self.db.add(log)
                    self.db.commit()

                    results['results'].append({
                        'device': device_ip,
                        'success': result['success'],
                        'error': result.get('error')
                    })

                    # Delay between comments
                    delay = random.uniform(self.comment_delay_min, self.comment_delay_max)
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
            self.db.commit()

        except Exception as e:
            logger.error(f"Batch processing error: {e}")
            run.status = 'failed'
            self.db.commit()
        finally:
            self.is_running = False

        return results

    def get_automation_status(self) -> Dict:
        """Get current automation status"""
        devices = self.db.query(Device).filter(Device.status == 'active').count()
        return {
            'is_running': self.is_running,
            'current_run_id': self.current_run_id,
            'devices_active': devices,
            'timestamp': datetime.now().isoformat()
        }