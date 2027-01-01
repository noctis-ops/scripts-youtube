# -*- coding: utf-8 -*-
"""Gemini Context Caching (fail-soft): يخزّن كتل المراجع الثابتة للكاتب في ذاكرة Gemini
السياقية لمدة 60 دقيقة ويعيد استعمالها عبر الجلسات والدفعات، فيوفّر إعادة إرسال
المبادئ وبيانات القنوات في كل مرة (توكنز وحصة أقل واستجابة أسرع).

الضمانات:
  * لا يرمي استثناءً أبداً؛ أي فشل (توكنز دون الحد الأدنى، قيود الباقة المجانية،
    نموذج لا يدعم الكاش، غياب مكتبة genai) يعيد "" فيعمل السكربت بالوضع القياسي النصي.
  * يُنشأ الكاش فقط عند تغيّر بصمة المحتوى (Hash) أو انتهاء الصلاحية، ويُحفظ
    (cache_name, expires_at, fingerprint) لكل نموذج في scripts/.gemini_cache_state.json.
  * الإيقاف اليدوي: GEMINI_CONTEXT_CACHE=0
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / ".gemini_cache_state.json"
TTL_SEC = 3600                 # 60 دقيقة كما هو مطلوب
EXPIRY_MARGIN_SEC = 120        # جدّد قبل الانتهاء الفعلي بهامش أمان
MIN_CACHE_TOKENS = 2048        # حد خوادم Gemini الأدنى التقريبي لإنشاء الكاش

_printed = False


def _print_once(msg: str) -> None:
    global _printed
    if not _printed:
        _printed = True
        print(msg, flush=True)


def _disabled() -> bool:
    return os.environ.get("GEMINI_CONTEXT_CACHE", "").strip().casefold() in ("0", "false", "off", "no")


def _load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _estimate_tokens(text: str) -> int:
    """تقدير خشن محافظ (4 أحرف/توكن) — يكفي لقرار المحاولة/التخطي؛ الحكم النهائي للخادم."""
    return max(1, len(text) // 4)


def ensure_cache(client, model: str, reference_text: str) -> str:
    """يعيد اسم كاش صالح لهذا النموذج وهذا المحتوى، أو "" للوضع القياسي. لا يرمي أبداً."""
    try:
        if _disabled():
            _print_once("[كاش Gemini] معطّل يدوياً (GEMINI_CONTEXT_CACHE=0) — الوضع القياسي")
            return ""
        text = (reference_text or "").strip()
        if not text or _estimate_tokens(text) < MIN_CACHE_TOKENS:
            _print_once("[كاش Gemini] غير متاح — يعمل بالوضع القياسي")
            return ""
        fp = _fingerprint(text)
        state = _load_state()
        entry = state.get(model) if isinstance(state.get(model), dict) else {}
        now = time.time()
        try:
            expires_at = float(entry.get("expires_at") or 0)
        except (TypeError, ValueError):
            expires_at = 0.0
        if entry.get("cache_name") and entry.get("fingerprint") == fp and expires_at > now + EXPIRY_MARGIN_SEC:
            _print_once("[كاش Gemini] مفعّل (وفّر إرسال المراجع)")
            return str(entry["cache_name"])

        from google.genai import types
        caches = getattr(client, "caches", None)
        if caches is None:
            raise AttributeError("genai client has no caches API")
        created = caches.create(
            model=model,
            config=types.CreateCachedContentConfig(contents=text, ttl=f"{TTL_SEC}s"),
        )
        name = str(getattr(created, "name", "") or "")
        if not name:
            raise ValueError("empty cache name returned")
        new_expiry = now + TTL_SEC
        try:
            expire_time = getattr(created, "expire_time", None)
            if expire_time is not None and hasattr(expire_time, "timestamp"):
                new_expiry = float(expire_time.timestamp())
        except Exception:
            pass
        state[model] = {"cache_name": name, "expires_at": new_expiry, "fingerprint": fp}
        _save_state(state)
        _print_once("[كاش Gemini] مفعّل (وفّر إرسال المراجع)")
        return name
    except Exception:
        _print_once("[كاش Gemini] غير متاح — يعمل بالوضع القياسي")
        return ""
