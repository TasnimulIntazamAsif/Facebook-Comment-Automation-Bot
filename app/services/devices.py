# app/services/devices.py
"""The phone list and defaults live in config.json"""
import json
from typing import List

from app.config import BASE_DIR

CONFIG_PATH = BASE_DIR / "config.json"


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_config(cfg: dict) -> dict:
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    return cfg


def configured_devices() -> List[str]:
    return [d.strip() for d in load_config().get("devices", []) if d and d.strip()]
