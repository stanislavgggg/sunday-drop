"""
spend_guard.py — minimal in-process caps on paid LLM calls (added 2026-12-05).

Everything is in memory (resets when the process restarts) and env-configurable:

  USER_DAILY_LLM_CAP          max LLM-backed replies per Telegram user per UTC day.
                              Default 40. 0 = no cap. Over the cap the bot answers
                              with a short canned text instead of calling the LLM.
  PRED_MAX_LLM_CALLS_PER_KEY  max LLM calls per prediction cache key (day+lang)
                              per UTC day. Default 6. 0 = no cap.
  PRED_MIN_RETRY_SEC          min seconds between two LLM calls for the same
                              prediction key (backoff when the AI keeps failing
                              and the empty/fallback result is not cached).
                              Default 600.
  SIGNAL_MAX_LLM_CALLS_PER_RUN  max LLM calls inside one broadcast run. Default 10.
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger(__name__)


def _int_env(name: str, default: int) -> int:
    try:
        return int(str(os.getenv(name, default)).strip())
    except (TypeError, ValueError):
        return default


USER_DAILY_LLM_CAP = _int_env("USER_DAILY_LLM_CAP", 40)
PRED_MAX_LLM_CALLS_PER_KEY = _int_env("PRED_MAX_LLM_CALLS_PER_KEY", 6)
PRED_MIN_RETRY_SEC = _int_env("PRED_MIN_RETRY_SEC", 600)
SIGNAL_MAX_LLM_CALLS_PER_RUN = _int_env("SIGNAL_MAX_LLM_CALLS_PER_RUN", 10)

_lock = threading.Lock()
_day = ""
_user_counts: dict = {}
_key_counts: dict = {}
_key_last: dict = {}
_capped_logged: set = set()


def _roll_day() -> None:
    global _day, _user_counts, _key_counts, _key_last, _capped_logged
    today = time.strftime("%Y-%m-%d", time.gmtime())
    if today != _day:
        _day = today
        _user_counts, _key_counts, _key_last, _capped_logged = {}, {}, {}, set()


def under_user_cap(user_id) -> bool:
    """Peek: is this user still under today's cap (does not count)."""
    if USER_DAILY_LLM_CAP <= 0:
        return True
    with _lock:
        _roll_day()
        return _user_counts.get(user_id, 0) < USER_DAILY_LLM_CAP


def allow_user(user_id) -> bool:
    """Count one LLM-backed reply for this user; False when over today's cap."""
    if USER_DAILY_LLM_CAP <= 0:
        return True
    with _lock:
        _roll_day()
        n = _user_counts.get(user_id, 0)
        if n >= USER_DAILY_LLM_CAP:
            if user_id not in _capped_logged:
                _capped_logged.add(user_id)
                log.warning("spend_guard: user %s hit USER_DAILY_LLM_CAP=%d", user_id, USER_DAILY_LLM_CAP)
            return False
        _user_counts[user_id] = n + 1
        return True


def allow_key(key: str) -> bool:
    """One more LLM call for a prediction key? Max N per day, min spacing between calls."""
    now = time.monotonic()
    with _lock:
        _roll_day()
        n = _key_counts.get(key, 0)
        last = _key_last.get(key)
        if PRED_MAX_LLM_CALLS_PER_KEY > 0 and n >= PRED_MAX_LLM_CALLS_PER_KEY:
            return False
        if last is not None and PRED_MIN_RETRY_SEC > 0 and now - last < PRED_MIN_RETRY_SEC:
            return False
        _key_counts[key] = n + 1
        _key_last[key] = now
        return True


_CAPPED_TEXT = {
    "es": "Por hoy ya hablamos bastante 🙂 Mañana sigo contigo — mientras tanto revisa el menú.",
    "en": "We've chatted a lot today 🙂 I'll be back with you tomorrow — meanwhile check the menu.",
    "ru": "На сегодня мы уже много пообщались 🙂 Завтра продолжим — пока загляни в меню.",
    "pt": "Já conversamos bastante hoje 🙂 Amanhã continuo contigo — enquanto isso, veja o menu.",
    "lt": "Šiandien jau daug pasikalbėjome 🙂 Rytoj tęsime — kol kas pažiūrėk meniu.",
}


def capped_reply(lang: str) -> dict:
    """Same shape as ai_agent.get_ai_response() result, without calling the LLM."""
    text = _CAPPED_TEXT.get((lang or "en")[:2].lower(), _CAPPED_TEXT["en"])
    return {"text": text, "intent": "just_browsing", "barrier": None, "next": None}
