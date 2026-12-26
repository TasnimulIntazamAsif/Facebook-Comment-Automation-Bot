# app/services/ai.py
"""
AI comment rephrasing. The admin picks a provider and API key on the AI
settings page; the key is stored encrypted and only ever used from the server.

Providers:
  openai    https://api.openai.com/v1         (chat completions)
  deepseek  https://api.deepseek.com          (OpenAI-compatible)
  gemini    generativelanguage.googleapis.com (generateContent)
  custom    any OpenAI-compatible base URL
"""
import json
import logging
import math
import re
import unicodedata
from datetime import datetime
from typing import List, Optional

import requests
from sqlalchemy.orm import Session

from app.models import AppSetting, User
from app.services.audit import audit
from app.services.secret_box import decrypt, encrypt, hint

logger = logging.getLogger(__name__)

PROVIDERS = {
    "openai": {"label": "OpenAI", "base_url": "https://api.openai.com/v1", "model": "gpt-4o-mini"},
    "gemini": {"label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta", "model": "gemini-2.5-flash"},
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat"},
    "custom": {"label": "Other (OpenAI-compatible)", "base_url": "", "model": ""},
}
TIMEOUT_SECONDS = 60
MAX_COMMENTS = 200
BATCH_SIZE = 25    # comments per request: models lose count and repeat themselves in long lists
EXTRA_ROUNDS = 3   # more requests to replace missing or repeated comments

KEYS = ("ai.provider", "ai.model", "ai.base_url", "ai.api_key")


class AIError(Exception):
    """Something the admin can fix (no key, provider error, bad answer). Never contains the key."""


# ---------------- settings ----------------

def _get(db: Session, key: str) -> Optional[str]:
    row = db.get(AppSetting, key)
    return row.value if row else None


def _set(db: Session, key: str, value: Optional[str], admin: User) -> None:
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key)
        db.add(row)
    row.value = value
    row.updated_by = admin.id
    row.updated_at = datetime.now()


def load_config(db: Session) -> dict:
    """Full config including the decrypted key (server-side use only)"""
    provider = _get(db, "ai.provider") or ""
    defaults = PROVIDERS.get(provider, {})
    return {
        "provider": provider,
        "model": _get(db, "ai.model") or defaults.get("model", ""),
        "base_url": _get(db, "ai.base_url") or defaults.get("base_url", ""),
        "api_key": decrypt(_get(db, "ai.api_key")),
        "key_unreadable": bool(_get(db, "ai.api_key")) and decrypt(_get(db, "ai.api_key")) is None,
    }


def public_config(db: Session) -> dict:
    """What the settings page may see: never the key itself"""
    cfg = load_config(db)
    return {
        "provider": cfg["provider"] or None,
        "model": cfg["model"] or None,
        "base_url": cfg["base_url"] or None,
        "has_key": bool(cfg["api_key"]),
        "key_hint": hint(cfg["api_key"]),
        "key_unreadable": cfg["key_unreadable"],
        "configured": bool(cfg["provider"] and cfg["api_key"] and cfg["model"]),
        "providers": [{"value": k, **v} for k, v in PROVIDERS.items()],
    }


def save_config(db: Session, admin: User, provider: str, model: Optional[str], base_url: Optional[str],
                api_key: Optional[str], clear_key: bool = False) -> None:
    """api_key None = keep the saved one; clear_key removes it"""
    if provider not in PROVIDERS:
        raise AIError("Unknown provider")
    if provider == "custom" and not (base_url or "").strip():
        raise AIError("Enter the base URL of the OpenAI-compatible API")
    if base_url and not re.match(r"^https?://", base_url.strip()):
        raise AIError("The base URL must start with https://")
    _set(db, "ai.provider", provider, admin)
    _set(db, "ai.model", (model or "").strip() or None, admin)
    _set(db, "ai.base_url", (base_url or "").strip().rstrip("/") or None, admin)
    if clear_key:
        _set(db, "ai.api_key", None, admin)
    elif api_key and api_key.strip():
        _set(db, "ai.api_key", encrypt(api_key.strip()), admin)
    audit(db, admin.id, "ai.settings_update", None, None,
          f"provider={provider} model={(model or '').strip() or 'default'}"
          + (" key=cleared" if clear_key else " key=updated" if api_key and api_key.strip() else ""))


# ---------------- calling the provider ----------------

def _error_text(resp: requests.Response) -> str:
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else None
        msg = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else None
        return (msg or resp.text)[:300]
    except ValueError:
        return resp.text[:300]


def complete(cfg: dict, system: str, prompt: str, temperature: float = 0.9) -> str:
    """One chat completion; returns the text. Raises AIError."""
    provider, model, key = cfg["provider"], cfg["model"], cfg["api_key"]
    if not provider or not key:
        raise AIError("AI is not set up yet. An admin can add an API key on the AI settings page.")
    if not model:
        raise AIError("Choose a model on the AI settings page")
    try:
        if provider == "gemini":
            url = f"{cfg['base_url'] or PROVIDERS['gemini']['base_url']}/models/{model}:generateContent"
            resp = requests.post(url, headers={"x-goog-api-key": key}, timeout=TIMEOUT_SECONDS, json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": temperature},
            })
            if resp.status_code != 200:
                raise AIError(f"Gemini error {resp.status_code}: {_error_text(resp)}")
            parts = resp.json()["candidates"][0]["content"]["parts"]
            return "".join(p.get("text", "") for p in parts)
        url = f"{cfg['base_url'] or PROVIDERS[provider]['base_url']}/chat/completions"
        resp = requests.post(url, headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT_SECONDS, json={
            "model": model,
            "temperature": temperature,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        })
        if resp.status_code != 200:
            raise AIError(f"{PROVIDERS[provider]['label']} error {resp.status_code}: {_error_text(resp)}")
        return resp.json()["choices"][0]["message"]["content"] or ""
    except requests.Timeout:
        raise AIError("The AI provider took too long to answer. Try again.")
    except requests.RequestException as e:
        raise AIError(f"Could not reach the AI provider: {type(e).__name__}")
    except (KeyError, IndexError, TypeError, ValueError):
        raise AIError("The AI provider sent an answer in an unexpected format")


# ---------------- rephrasing ----------------

SYSTEM_PROMPT = """You rewrite short Facebook comments.
Rules:
- Keep each comment's meaning and tone. Do not add facts, prices, links, phone numbers or claims.
- Keep the language and script of the originals: Bangla stays in Bangla script, English stays English, mixed stays mixed.
- Make every comment worded differently from the others and from the originals; vary length a little.
- Sound natural and casual, like a short comment a real reader would write. Keep each under 200 characters.
- No hashtags, no numbering, no quotation marks around the comment. Use emoji only if the originals do.
- Reply with ONLY a JSON array of strings, nothing else."""


def parse_comments(text: str) -> List[str]:
    """Pull a list of comments out of the model's reply (JSON array, or one per line as a fallback)"""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    items = []
    if start != -1 and end > start:
        try:
            data = json.loads(text[start:end + 1])
            items = [str(x) for x in data if isinstance(x, (str, int, float))]
        except json.JSONDecodeError:
            items = []
    if not items:
        items = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line) for line in text.splitlines()]
    cleaned, seen = [], set()
    for c in items:
        c = c.strip().strip('"').strip("“”").strip()
        if c and c.lower() not in seen:
            seen.add(c.lower())
            cleaned.append(c[:1000])
    return cleaned


def _same_key(text: str) -> str:
    """Comments that differ only in case, spaces, punctuation or emoji count as the same"""
    text = unicodedata.normalize("NFC", text).casefold()
    # by category, not \w: Bangla vowel signs are marks and must be kept
    return "".join(ch for ch in text if unicodedata.category(ch)[0] not in "PSZC") or text.strip()


def rephrase(db: Session, samples: List[str], count: int, instructions: Optional[str] = None,
             admin: Optional[User] = None, avoid: Optional[List[str]] = None) -> List[str]:
    """
    Up to `count` reworded comments based on the samples, one per device: all different from each other,
    from the samples and from `avoid` (comments other devices already have). Asks again while some are
    missing or repeated; returns fewer rather than repeat one. Raises AIError if there are none.
    """
    samples = [s.strip() for s in samples if s and s.strip()]
    if not samples:
        raise AIError("There are no comments to rephrase")
    count = max(1, min(count, MAX_COMMENTS))
    cfg = load_config(db)
    used = [a.strip() for a in avoid or [] if a and a.strip()]
    seen = {_same_key(t) for t in samples + used}
    result: List[str] = []
    empty_rounds = 0
    for _ in range(math.ceil(count / BATCH_SIZE) + EXTRA_ROUNDS):
        want = min(BATCH_SIZE, count - len(result))
        prompt = (f"Original comments:\n{json.dumps(samples, ensure_ascii=False, indent=0)}\n\n"
                  f"Write exactly {want} different comments based on these. Each one is posted by a different person "
                  "on the same post, so no two may share the same wording or opening.")
        taken = used + result
        if taken:
            prompt += ("\nThese are already used. Don't repeat them or write near copies:\n"
                       + json.dumps(taken[-MAX_COMMENTS:], ensure_ascii=False, indent=0))
        if instructions and instructions.strip():
            prompt += f"\nExtra instructions from the admin: {instructions.strip()[:500]}"
        try:
            answer = parse_comments(complete(cfg, SYSTEM_PROMPT, prompt))
        except AIError:
            if result:
                break  # keep what we already have
            raise
        before = len(result)
        for c in answer:
            key = _same_key(c)
            if key not in seen and len(result) < count:
                seen.add(key)
                result.append(c)
        if len(result) >= count:
            break
        empty_rounds = empty_rounds + 1 if len(result) == before else 0
        if empty_rounds == 2:
            break
    if not result:
        raise AIError("The AI did not return any new comments. Try again.")
    if admin:
        audit(db, admin.id, "ai.rephrase", None, None, f"{len(samples)} samples -> {len(result)} of {count} comments")
    return result
