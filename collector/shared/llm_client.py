"""The one place LivePath calls an AI model: Groq's free tier, via its OpenAI-compatible API.

chat(feature, messages, ...) returns the reply text, or None when AI is off for that feature
(src/llm_policy.py), the daily cap is reached, or anything fails, so every caller falls back
to its no-AI path. Failures are logged, never raised. The key is read from the environment and
never logged."""

import os
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from collector.shared.llm_policy import KEY_ENV, llm_enabled

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# Groq recommends gpt-oss-120b in place of Llama 3.3 70B on free and developer plans
# (console.groq.com/docs/changelog). Override with the GROQ_MODEL secret.
DEFAULT_MODEL = "openai/gpt-oss-120b"
TIMEOUT_SECONDS = 30
CAP_ENV = "LIVEPATH_AI_DAILY_CAP"
DEFAULT_DAILY_CAP = 500

_lock = threading.Lock()
_usage = {"day": "", "calls": 0}


def model_id() -> str:
    return os.environ.get("GROQ_MODEL", "").strip() or DEFAULT_MODEL


def daily_cap() -> int:
    try:
        return max(0, int(os.environ.get(CAP_ENV, DEFAULT_DAILY_CAP)))
    except ValueError:
        return DEFAULT_DAILY_CAP


def _take_slot() -> bool:
    """Counts one call against today's cap (UTC). False when the cap is reached."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _lock:
        if _usage["day"] != today:
            _usage.update(day=today, calls=0)
        if _usage["calls"] >= daily_cap():
            return False
        _usage["calls"] += 1
        return True


def calls_today() -> int:
    return _usage["calls"]


def chat(feature: str, messages: List[Dict[str, str]], max_tokens: int = 500, temperature: float = 0.2,
         json_mode: bool = False) -> Optional[str]:
    if not llm_enabled(feature):
        return None
    if not _take_slot():
        print(f"[llm] daily cap of {daily_cap()} AI calls reached; {feature} uses its no-AI path until tomorrow (UTC)")
        return None
    model = model_id()
    body: Dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
    if model.startswith("openai/gpt-oss"):
        body["reasoning_effort"] = "low"
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    try:
        resp = requests.post(
            GROQ_URL, json=body, timeout=TIMEOUT_SECONDS,
            headers={"Authorization": f"Bearer {os.environ.get(KEY_ENV, '').strip()}"},
        )
        if resp.status_code == 429 and "per day" in resp.text:
            # Groq's own daily limit: every further call today would fail the same way.
            with _lock:
                _usage["calls"] = max(_usage["calls"], daily_cap())
            print(f"[llm] {feature}: Groq's daily request limit is used up; no more AI calls until tomorrow (UTC)")
            return None
        if resp.status_code != 200:
            print(f"[llm] {feature}: Groq returned HTTP {resp.status_code}: {resp.text[:200]}")
            return None
        text = ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        text = text.strip()
        if not text:
            print(f"[llm] {feature}: empty reply from {model}")
        return text or None
    except Exception as e:
        print(f"[llm] {feature}: call to {model} failed: {type(e).__name__}: {e}")
        return None
