# utils.py
"""Utility helpers for Facebook automation bots.
Provides:
- run_adb_command: execute an adb command for a specific device.
- retry: decorator for retrying functions with exponential back‑off.
- setup_logger: configure a rotating file logger.
"""

import logging
from logging.handlers import RotatingFileHandler
import subprocess
import time
from pathlib import Path
from typing import List, Tuple, Callable, Any, TypeVar, cast

T = TypeVar("T")


def run_adb_command(adb_path: str, device: str, command_list: List[str]) -> Tuple[str, str, bool]:
    """Run an ADB command for *device*.

    Returns a tuple of (stdout, stderr, success).
    ``adb_path`` is the full path to the adb executable or just "adb" if it's on the PATH.
    """
    full_cmd = [adb_path, "-s", device] + command_list
    try:
        result = subprocess.run(full_cmd, capture_output=True, timeout=30)
        stdout = result.stdout.decode("utf-8", errors="ignore")
        stderr = result.stderr.decode("utf-8", errors="ignore")
        return stdout, stderr, result.returncode == 0
    except Exception as e:
        return "", str(e), False


def retry(max_attempts: int = 3, backoff_factor: float = 1.5):
    """Decorator to retry a function.

    ``max_attempts``: total attempts (initial call + retries).
    ``backoff_factor``: multiplier for exponential back‑off (seconds).
    """
    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        def wrapper(*args: Any, **kwargs: Any) -> T:
            delay = 1.0
            attempt = 0
            while True:
                attempt += 1
                try:
                    return cast(T, func(*args, **kwargs))
                except Exception as exc:
                    if attempt >= max_attempts:
                        raise
                    logging.debug(
                        "Retry %s/%s for %s due to %s",
                        attempt,
                        max_attempts,
                        func.__name__,
                        exc,
                    )
                    time.sleep(delay)
                    delay *= backoff_factor
        return wrapper
    return decorator


def setup_logger(name: str = "bot", log_dir: Path = Path("logs"), level: int = logging.INFO) -> logging.Logger:
    """Configure a rotating file logger.

    Logs are written to ``log_dir/<name>_<timestamp>.log`` with a 5 MiB size limit and 3 backups.
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(name)
    logger.setLevel(level)
    if not logger.handlers:
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        log_path = log_dir / f"{name}_{timestamp}.log"
        handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S"
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        # Also output to console for immediate feedback
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        logger.addHandler(console)
    return logger
