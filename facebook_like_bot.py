#!/usr/bin/env python3
"""
Facebook Like Automation Bot
Improved version with configurable options, retry logic, and structured logging.
"""

import argparse
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Tuple, Optional, Callable, Any

# ---------- Utility Imports ----------
# utils module will be created alongside this file
from utils import run_adb_command, retry, setup_logger

# ---------- Configuration ----------
DEFAULT_CONFIG_PATH = Path(__file__).with_name("config.json")

@dataclass
class BotConfig:
    devices: List[str] = field(default_factory=lambda: [])
    facebook_package: str = "com.facebook.katana"
    default_post_url: str = "https://www.facebook.com/share/p/1J6Sbpairq/"
    app_launch_wait: int = 5
    page_load_wait: int = 9
    click_delay: float = 2.5
    wait_after_like: int = 4
    log_file: str = "facebook_likes_log.json"
    max_retries: int = 3
    retry_backoff: float = 1.5  # multiplier for exponential backoff

    @staticmethod
    def load_from_file(path: Path) -> "BotConfig":
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return BotConfig(**data)
            except Exception as e:
                logging.error("Failed to load config from %s: %s", path, e)
        # Fallback to defaults
        return BotConfig()

    def merge_cli_args(self, args: argparse.Namespace) -> None:
        if args.url:
            self.default_post_url = args.url
        if args.max_retries is not None:
            self.max_retries = args.max_retries
        if args.devices:
            self.devices = args.devices

# ---------- Bot Implementation ----------
class FacebookLikeBot:
    def __init__(self, config: BotConfig, logger: logging.Logger):
        self.config = config
        self.logger = logger
        self.results: List[Dict] = []
        self.success_count = 0
        self.failed_count = 0
        self.adb_path = self._detect_adb()
        self.devices = self.config.devices
        self._load_log()

    def _detect_adb(self) -> str:
        possible = [r"C:\\platform-tools\\adb.exe", r"C:\\platform-tools\\adb"]
        for p in possible:
            if os.path.exists(p):
                self.logger.debug("ADB found at %s", p)
                return p
        self.logger.warning("ADB not found in default locations; assuming 'adb' is in PATH")
        return "adb"

    def _load_log(self) -> None:
        if os.path.exists(self.config.log_file):
            try:
                with open(self.config.log_file, "r", encoding="utf-8") as f:
                    self.results = json.load(f)
            except Exception as e:
                self.logger.error("Failed to read log file %s: %s", self.config.log_file, e)
                self.results = []
        else:
            self.results = []

    def _save_log(self) -> None:
        try:
            with open(self.config.log_file, "w", encoding="utf-8") as f:
                json.dump(self.results, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self.logger.error("Failed to write log file %s: %s", self.config.log_file, e)

    # ----- ADB Wrapper with Retry -----
    @retry(max_attempts=3, backoff_factor=1.5)
    def _run_adb(self, device: str, cmd: List[str]) -> Tuple[str, str, bool]:
        return run_adb_command(self.adb_path, device, cmd)

    def check_device_ready(self, device: str) -> bool:
        stdout, _, success = self._run_adb(device, ["shell", "echo", "ready"])
        ready = success and "ready" in stdout
        self.logger.debug("Device %s ready: %s", device, ready)
        return ready

    def get_ui_dump_coordinates(self, device: str, target_text: str) -> Optional[Tuple[int, int]]:
        # Dump UI hierarchy
        self._run_adb(device, ["shell", "uiautomator", "dump", "/data/local/tmp/uidump.xml"])
        stdout, _, success = self._run_adb(device, ["shell", "cat", "/data/local/tmp/uidump.xml"])
        if not success or not stdout:
            self.logger.debug("Failed to obtain UI dump for device %s", device)
            return None
        pattern = rf'text=\"{re.escape(target_text)}\".*?bounds=\"\[(\d+),(\d+)\]\[(\d+),(\d+)\]\"'
        match = re.search(pattern, stdout, re.IGNORECASE)
        if not match:
            # Fallback to resource‑id based detection (common for Like button)
            fallback_pattern = r"resource-id=.*?like.*?bounds=\"\[(\d+),(\d+)\]\[(\d+),(\d+)\]\""
            match = re.search(fallback_pattern, stdout, re.IGNORECASE)
        if match:
            x1, y1, x2, y2 = map(int, match.groups())
            return (int((x1 + x2) / 2), int((y1 + y2) / 2))
        return None

    def launch_facebook(self, device: str) -> bool:
        self.logger.info("Force‑stopping and launching Facebook on %s", device)
        self._run_adb(device, ["shell", "am", "force-stop", self.config.facebook_package])
        time.sleep(1.5)
        self._run_adb(
            device,
            [
                "shell",
                "monkey",
                "-p",
                self.config.facebook_package,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
        )
        time.sleep(self.config.app_launch_wait)
        return True

    def navigate_to_post(self, device: str, url: Optional[str] = None) -> bool:
        post_url = url if url else self.config.default_post_url
        self.logger.info("Navigating to post: %s", post_url)
        cmd = [
            "shell",
            "am",
            "start",
            "-a",
            "android.intent.action.VIEW",
            "-f",
            "0x10000000",
            "-f",
            "0x00008000",
            "-d",
            post_url,
        ]
        self._run_adb(device, cmd)
        time.sleep(self.config.page_load_wait)
        return True

    def click_like_button(self, device: str) -> bool:
        self.logger.debug("Scrolling to make Like button visible")
        self._run_adb(device, ["shell", "input", "swipe", "500", "1400", "500", "800", "400"])
        time.sleep(1.5)
        possible_texts = ["Like", "পছন্দ করুন", "Like button", "পছন্দ"]
        coords = None
        for txt in possible_texts:
            coords = self.get_ui_dump_coordinates(device, txt)
            if coords:
                self.logger.debug("Found Like button via text '%s' at %s", txt, coords)
                break
        if not coords:
            self.logger.warning("Like button not found by text; using fallback coordinates")
            fallback = [(180, 1350), (180, 1200)]
            coords = fallback[0]
        x, y = coords
        self._run_adb(device, ["shell", "input", "tap", str(x), str(y)])
        time.sleep(self.config.click_delay)
        return True

    def like_on_facebook(self, device: str, url: Optional[str] = None, index: int = 0) -> Dict:
        result = {
            "device": device,
            "url": url if url else self.config.default_post_url,
            "status": "failed",
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "index": index,
        }
        self.logger.info("Processing device %s (%d of %d)", device, index, len(self.devices))
        try:
            if not self.check_device_ready(device):
                self.logger.error("Device %s not ready", device)
                return result
            self.launch_facebook(device)
            self.navigate_to_post(device, url)
            self.click_like_button(device)
            result["status"] = "success"
            self.success_count += 1
            self.logger.info("Like succeeded on %s", device)
        except Exception as e:
            self.logger.exception("Error while processing device %s: %s", device, e)
        finally:
            time.sleep(random.uniform(2, 4))
            self.results.append(result)
            self._save_log()
        return result

    def run(self) -> None:
        self.logger.info("Starting Facebook Like Bot")
        # Ensure ADB server is running
        subprocess.run([self.adb_path, "start-server"], capture_output=True)
        time.sleep(1)
        for idx, device in enumerate(self.devices, 1):
            self.like_on_facebook(device, self.config.default_post_url, idx)
        failed = len(self.devices) - self.success_count
        self.logger.info("Run complete – success: %d, failed: %d", self.success_count, failed)

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Facebook Like Bot")
    parser.add_argument("--url", help="Facebook post URL to like (overrides default)")
    parser.add_argument(
        "--devices",
        nargs="*",
        help="Space‑separated list of device IPs (overrides config file)",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        help="Maximum retry attempts for ADB commands",
    )
    return parser.parse_args()

def main() -> int:
    config = BotConfig.load_from_file(DEFAULT_CONFIG_PATH)
    args = parse_args()
    config.merge_cli_args(args)
    if args.max_retries is not None:
        config.max_retries = args.max_retries
    logger = setup_logger(name="facebook_like_bot", log_dir=Path("logs"))
    if not config.devices:
        logger.error("No devices configured. Please add devices to config.json or use --devices flag.")
        return 1
    bot = FacebookLikeBot(config, logger)
    bot.run()
    return 0

if __name__ == "__main__":
    sys.exit(main())