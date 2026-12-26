# app/services/devices.py
"""
The phone list, device groups and defaults live in config.json.

A device group is a name for an IP range, e.g. {"name": "Office A", "range": "192.168.2.0/24"}.
A phone belongs to the group whose range contains its IP, and is shown as "<group>-<last part of the IP>".
A phone is always identified by its full ip:port, so phones in different ranges never clash.
"""
import ipaddress
import json
import re
from typing import Dict, List, Optional, Tuple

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


# ---------------- groups ----------------

def parse_range(text: str) -> Tuple[int, int]:
    """First and last address of 192.168.2.0/24, 192.168.2.x or 192.168.2.10-50. Raises ValueError."""
    text = (text or "").strip().lower()
    try:
        if re.fullmatch(r"\d+\.\d+\.\d+\.[x*]", text):
            text = text[:-1] + "0/24"
        if "-" in text:
            first, last = (p.strip() for p in text.split("-", 1))
            if last.isdigit():
                last = f"{first.rsplit('.', 1)[0]}.{last}"
            start, end = int(ipaddress.IPv4Address(first)), int(ipaddress.IPv4Address(last))
            if start > end:
                raise ValueError
            return start, end
        net = ipaddress.IPv4Network(text, strict=False)
        return int(net.network_address), int(net.broadcast_address)
    except ValueError:
        raise ValueError(f"'{text}' is not an IP range. Use 192.168.2.0/24, 192.168.2.x or 192.168.2.10-50") from None


def clean_groups(groups: List[dict]) -> List[dict]:
    """Check the groups before saving: names and ranges must not clash. Raises ValueError."""
    cleaned, seen = [], []
    for g in groups:
        name, text = (g.get("name") or "").strip(), (g.get("range") or "").strip()
        if not name:
            raise ValueError("Every device group needs a name")
        start, end = parse_range(text)
        for other, o_start, o_end in seen:
            if other.lower() == name.lower():
                raise ValueError(f"Two device groups are called '{name}'")
            if start <= o_end and o_start <= end:
                raise ValueError(f"The IP ranges of '{other}' and '{name}' overlap")
        seen.append((name, start, end))
        cleaned.append({"name": name, "range": text})
    return cleaned


def device_info(cfg: dict) -> Dict[str, dict]:
    """{serial: {group, label}} for every configured phone; group is None outside all ranges"""
    ranges = []
    for g in cfg.get("device_groups") or []:
        try:
            ranges.append((g["name"], *parse_range(g["range"])))
        except (KeyError, TypeError, ValueError):
            continue  # hand-edited config.json: ignore a broken group instead of failing the page
    return {s.strip(): _describe(s.strip(), ranges) for s in cfg.get("devices", []) if s and s.strip()}


def _describe(serial: str, ranges: List[Tuple[str, int, int]]) -> dict:
    ip, _, port = serial.partition(":")
    group: Optional[str] = None
    label = serial
    try:
        address = int(ipaddress.IPv4Address(ip))
    except ValueError:
        return {"group": None, "label": label}
    for name, start, end in ranges:
        if start <= address <= end:
            parts = ip.split(".")
            # a range wider than one /24 needs the third part too, or two phones could share a label
            short = parts[3] if start >> 8 == end >> 8 else ".".join(parts[2:])
            group, label = name, f"{name}-{short}" + (f":{port}" if port not in ("", "5555") else "")
            break
    return {"group": group, "label": label}
