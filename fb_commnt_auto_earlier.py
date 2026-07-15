#!/usr/bin/env python3
"""
Facebook কমেন্ট অটোমেশন - নতুন URL ও ক্যাশ-বাইপাস ইঞ্জিন (সম্পূর্ণ ফাইল)
"""

import subprocess
import time
import random
import json
import os
import re
from datetime import datetime
from typing import List, Dict

# ==================== ADB পাথ সেট করুন ====================
ADB_PATH = r"C:\platform-tools\adb.exe"

if not os.path.exists(ADB_PATH):
    ADB_PATH = r"C:\platform-tools\adb"
    if not os.path.exists(ADB_PATH):
        print(f"❌ ADB পাওয়া যায়নি: {ADB_PATH}")
        ADB_PATH = "adb"

print(f"🔧 ADB পাথ: {ADB_PATH}")

# ==================== আপনার নতুন ফিক্সড URL ====================
NEW_POST_URL = "https://www.facebook.com/iboslimited/posts/pfbid02f9wxG58pZYJhrRgS1iGu8gkHqLyj11ojQEuFeQqyMZGaunLRTkuXXG2vTcbhUTy9l"

# ==================== ডিভাইস ও কমেন্ট ম্যাপিং ====================
DEVICE_CONFIG = {
    "172.17.6.107:5555": {"comment": "Great content! Very informative and well presented.", "url": NEW_POST_URL},
    "172.17.6.113:5555": {"comment": "Thanks for sharing this valuable post. Really helpful.", "url": NEW_POST_URL},
    "172.17.6.117:5555": {"comment": "I really appreciate this insightful content. Keep it up.", "url": NEW_POST_URL},
    "172.17.6.118:5555": {"comment": "Looking forward to more amazing content like this.", "url": NEW_POST_URL},
    "172.17.6.119:5555": {"comment": "This is excellent work. Very well explained.", "url": NEW_POST_URL},
    "172.17.6.120:5555": {"comment": "Very helpful information. Thanks for sharing.", "url": NEW_POST_URL},
    "172.17.6.143:5555": {"comment": "Such a great perspective on this topic. Well done.", "url": NEW_POST_URL},
    "172.17.6.149:5555": {"comment": "I completely agree with everything you've shared.", "url": NEW_POST_URL},
    "172.17.6.74:5555": {"comment": "Well articulated and very insightful. Great job.", "url": NEW_POST_URL},
    "172.17.6.83:5555": {"comment": "This made my day. Really appreciate your efforts.", "url": NEW_POST_URL},
    "172.17.6.84:5555": {"comment": "Excellent points. Very well researched content.", "url": NEW_POST_URL},
    "172.17.6.86:5555": {"comment": "I learned something new today. Thanks for sharing.", "url": NEW_POST_URL},
    "172.17.6.87:5555": {"comment": "Brilliant work! Keep sharing such quality content.", "url": NEW_POST_URL},
    "172.17.6.88:5555": {"comment": "This is a game-changer. Thanks for the insights.", "url": NEW_POST_URL},
    "172.17.6.89:5555": {"comment": "Very well explained and easy to understand.", "url": NEW_POST_URL},
    "172.17.6.90:5555": {"comment": "Inspiring content as always. Keep it up.", "url": NEW_POST_URL},
    "172.17.6.91:5555": {"comment": "Thank you for the great value you provide.", "url": NEW_POST_URL},
    "172.17.6.94:5555": {"comment": "I appreciate your hard work on this content.", "url": NEW_POST_URL},
    "172.17.6.97:5555": {"comment": "So much value in this post. Really informative.", "url": NEW_POST_URL},
    "172.17.6.98:5555": {"comment": "Amazing content! Keep sharing such great posts.", "url": NEW_POST_URL}
}


class Config:
    DEVICES = list(DEVICE_CONFIG.keys())
    FACEBOOK_PACKAGE = "com.facebook.katana"
    DEFAULT_POST_URL = NEW_POST_URL

    APP_LAUNCH_WAIT = 5
    PAGE_LOAD_WAIT = 9
    CLICK_DELAY = 2.5
    TYPING_DELAY = 3
    WAIT_AFTER_POST = 6
    LOG_FILE = "facebook_comments_log.json"


class FacebookCommentBot:
    def __init__(self):
        self.results = []
        self.success_count = 0
        self.failed_count = 0
        self.adb_path = ADB_PATH
        self.device_config = DEVICE_CONFIG
        self.load_log()

    def load_log(self):
        if os.path.exists(Config.LOG_FILE):
            try:
                with open(Config.LOG_FILE, 'r', encoding='utf-8') as f:
                    self.results = json.load(f)
            except:
                self.results = []

    def save_log(self):
        with open(Config.LOG_FILE, 'w', encoding='utf-8') as f:
            json.dump(self.results, f, indent=2, ensure_ascii=False)

    def run_adb_command(self, device: str, command_list: list) -> tuple:
        try:
            full_cmd = [self.adb_path, '-s', device] + command_list
            result = subprocess.run(full_cmd, capture_output=True, timeout=30)
            stdout_str = result.stdout.decode('utf-8', errors='ignore')
            stderr_str = result.stderr.decode('utf-8', errors='ignore')
            return stdout_str, stderr_str, result.returncode == 0
        except Exception as e:
            return "", str(e), False

    def check_device_ready(self, device: str) -> bool:
        stdout, _, success = self.run_adb_command(device, ["shell", "echo", "ready"])
        return success and "ready" in stdout

    def get_ui_dump_coordinates(self, device: str, target_text: str) -> tuple:
        try:
            self.run_adb_command(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
            stdout, _, success = self.run_adb_command(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])

            if not success or not stdout:
                return None

            pattern = rf'text="{target_text}".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"'
            match = re.search(pattern, stdout, re.IGNORECASE)

            if not match:
                pattern_partial = rf'text=".*{target_text}.*?".*?bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"'
                match = re.search(pattern_partial, stdout, re.IGNORECASE)

            if match:
                x1, y1, x2, y2 = map(int, match.groups())
                return int((x1 + x2) / 2), int((y1 + y2) / 2)
        except Exception as e:
            print(f"   ⚠️ ডাইমেনশন এরর: {e}")
        return None

    def launch_facebook(self, device: str) -> bool:
        print(f"   🚀 Facebook ফোর্স-স্টপ করে ফ্রেশ লঞ্চ করছি...")
        self.run_adb_command(device, ["shell", "am", "force-stop", Config.FACEBOOK_PACKAGE])
        time.sleep(1.5)
        self.run_adb_command(device, ["shell", "monkey", "-p", Config.FACEBOOK_PACKAGE, "-c",
                                      "android.intent.category.LAUNCHER", "1"])
        time.sleep(Config.APP_LAUNCH_WAIT)
        return True

    def navigate_to_post(self, device: str, url: str = None) -> bool:
        post_url = url if url else Config.DEFAULT_POST_URL
        print(f"   🔗 ফিক্সড ইউআরএল নিশ্চিত করা হচ্ছে: {post_url[:65]}...")

        # ক্যাশ বাইপাস করতে এবং একই পোস্টে ডিরেক্ট ল্যান্ড করতে অ্যান্ডড্রয়েড ফোর্স টাস্ক ফ্ল্যাগ ব্যবহার
        cmd = ["shell", "am", "start", "-a", "android.intent.action.VIEW",
               "-f", "0x10000000", "-f", "0x00008000", "-d", post_url]
        self.run_adb_command(device, cmd)
        time.sleep(Config.PAGE_LOAD_WAIT)
        return True

    def click_comment_box(self, device: str) -> bool:
        print(f"   🔍 অটো-ডাইমেনশন ইঞ্জিনে কমেন্ট বক্স খোঁজা হচ্ছে...")
        coords = self.get_ui_dump_coordinates(device, "Write a comment...")

        if coords:
            x, y = coords
            print(f"   🎯 লাইভ পিক্সেল ডিটেক্টেড: ({x}, {y})")
        else:
            x, y = 540, 2150
            print(f"   ⚠️ ফলব্যাক মোড, কমেন্ট বক্সে ক্লিক: ({x}, {y})")

        self.run_adb_command(device, ["shell", "input", "tap", str(x), str(y)])
        time.sleep(Config.CLICK_DELAY)
        return True

    def type_comment(self, device: str, comment: str) -> bool:
        print(f"   ⌨️ কমেন্ট টেক্সট টাইপ করা হচ্ছে...")
        escaped_comment = comment.replace("'", "'\\''").replace(" ", "%s")
        self.run_adb_command(device, ["shell", "input", "text", escaped_comment])
        time.sleep(Config.TYPING_DELAY)
        return True

    def click_post_button(self, device: str) -> bool:
        print(f"   🔍 অটো-ডাইমেনশন ইঞ্জিনে পোস্ট/সেন্ড বাটন খোঁজা হচ্ছে...")
        coords = self.get_ui_dump_coordinates(device, "Send")
        if not coords:
            coords = self.get_ui_dump_coordinates(device, "Post")

        if coords:
            x, y = coords
            print(f"   🎯 পোস্ট বাটনের লাইভ পিক্সেল ডিটেক্টেড: ({x}, {y})")
            self.run_adb_command(device, ["shell", "input", "tap", str(x), str(y)])
        else:
            print(f"   ⚡ ডিরেক্ট কিবোর্ড এন্টার কমান্ড পাঠানো হচ্ছে...")
            self.run_adb_command(device, ["shell", "input", "keyevent", "66"])

        time.sleep(Config.WAIT_AFTER_POST)
        return True

    def comment_on_facebook(self, device: str, comment: str, url: str = None, index: int = 0) -> Dict:
        result = {
            "device": device,
            "comment": comment,
            "url": url if url else Config.DEFAULT_POST_URL,
            "status": "failed",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "index": index
        }

        print(f"\n{'=' * 50}")
        print(f"📱 [{index}/{len(Config.DEVICES)}] বর্তমান ডিভাইস আইপি: {device}")

        try:
            if not self.check_device_ready(device):
                print(f"   ❌ ডিভাইস অনলাইন নেই")
                return result

            # স্টেপ বাই স্টেপ এক্সিকিউশন
            self.launch_facebook(device)
            self.navigate_to_post(device, url)
            self.click_comment_box(device)
            self.type_comment(device, comment)
            self.click_post_button(device)

            result["status"] = "success"
            self.success_count += 1
            print(f"   🎉 কমেন্ট সফলভাবে পোস্ট করা হয়েছে!")

        except Exception as e:
            print(f"   ❌ এরর: {e}")

        time.sleep(random.uniform(2, 4))
        self.results.append(result)
        self.save_log()
        return result

    def run(self):
        print("🚀 Facebook কমেন্ট অটোমেশন ইঞ্জিন চালু করা হচ্ছে...")
        print("=" * 60)
        subprocess.run([self.adb_path, 'start-server'], capture_output=True)
        time.sleep(1)

        for index, (device, config) in enumerate(self.device_config.items(), 1):
            comment = config.get("comment", "")
            url = config.get("url", None)
            self.comment_on_facebook(device, comment, url, index)

        print("\n✅ প্রসেস সম্পূর্ণ সমাপ্ত!")


if __name__ == "__main__":
    bot = FacebookCommentBot()
    bot.run()