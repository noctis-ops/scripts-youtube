# -*- coding: utf-8 -*-
"""يحوّل prompts/principles.md وبيانات القنوات (data/gemini_skill_reference.json) إلى "مهارة" مضغوطة لبرومبت Gemini.

تُقرأ الملفات وقت التشغيل، فأي تحديث من radar.py أو تعديل يدوي على المبادئ يصل إلى البرومبت مباشرة.
"""
from __future__ import annotations
import json
import re
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PRINCIPLES_FILE = "prompts/principles.md"
CHANNEL_DATA_FILE = "data/gemini_skill_reference.json"
MAX_TITLES = 20
MAX_CAPTIONS = 14
MAX_TAGS = 25
MAX_KEYWORDS = 30
_EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_BRAND = re.compile(r"\bafv|america.?s? funniest|failarmy", re.IGNORECASE)     # وسوم قناة بعينها لا تنفع غيرها


def _find(relative: str) -> Path | None:
    """يبحث في جذر المستودع ثم بجوار السكربت (إن نُسخت الملفات إلى مجلد واحد)."""
    options = (SCRIPT_DIR.parent / relative, SCRIPT_DIR / relative, SCRIPT_DIR / Path(relative).name)
    return next((p for p in options if p.is_file()), None)


def _clean(text: str, limit: int = 110) -> str:
    text = re.sub(r"#\w+|https?://\S+", "", str(text))
    return re.sub(r"\s+", " ", text).strip(" |-_").replace('"', "'")[:limit]


def load_principles(log=print) -> str:
    path = _find(PRINCIPLES_FILE)
    if path is None:
        log(f"⚠️ {PRINCIPLES_FILE} غير موجود: البرومبت بلا مبادئ الهوك")
        return ""
    return path.read_text(encoding="utf-8-sig").strip()


def _captions(rows: list[dict]) -> list[str]:
    """السطر الأول من الوصف هو تعليق القناة على المقطع؛ نستبعد نصوص الاشتراك والروابط والمكرر من العنوان."""
    out = []
    for r in rows:
        first = str(r.get("description", "")).strip().splitlines()[:1]
        line = _clean(first[0]) if first else ""
        if len(line.split()) < 2 or re.search(r"subscribe|http|support me|watch .* now", first[0], re.IGNORECASE):
            continue
        if line != _clean(r.get("title", "")) and line not in out:
            out.append(line)
    return out


def load_channel_skill(log=print) -> str:
    path = _find(CHANNEL_DATA_FILE)
    if path is None:
        log(f"⚠️ {CHANNEL_DATA_FILE} غير موجود: البرومبت بلا مهارة القنوات (شغّل data/radar.py)")
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        rows = sorted((r for r in data["viral_shorts_reference_dataset"] if _clean(r.get("title", ""))),
                      key=lambda r: -float(r.get("views") or 0))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        log(f"⚠️ تعذّرت قراءة {path.name}: {exc}")
        return ""
    if not rows:
        return ""
    titles = [_clean(r["title"]) for r in rows]
    lengths = sorted(len(_EMOJI.sub("", t).split()) for t in titles)
    q1, median, q3 = (lengths[int((len(lengths) - 1) * f)] for f in (0.25, 0.5, 0.75))
    emoji_share = sum(bool(_EMOJI.search(t)) for t in titles) * 100 // len(titles)
    channels = {str(r.get("channel_title", "")).casefold() for r in rows}
    tags = Counter(t.casefold() for r in rows for t in (r.get("tags") or [])
                   if not _BRAND.search(t) and t.casefold() not in channels)
    keywords = [_clean(k, 60) for k in data.get("top_searched_keywords", [])][:MAX_KEYWORDS]
    log(f"  [مهارة القنوات] {len(rows)} فيديو مرجعي من {path.name}")
    title_lines = "\n".join(f'  - "{t}" ({float(r.get("views") or 0) / 1e6:.0f}M)'
                            for t, r in list(zip(titles, rows))[:MAX_TITLES])
    caption_lines = "\n".join(f'  - "{c}"' for c in _captions(rows)[:MAX_CAPTIONS])
    return f"""Measured on {len(rows)} real Shorts with 10M+ views:
- Title length: median {median} words, middle half {q1}-{q3}. {emoji_share}% of titles carry an emoji.
TITLES THAT WON (views):
{title_lines}
HOW THESE CHANNELS COMMENT ON A CLIP (learn the narrator voice for labels, voice lines and hook lines):
{caption_lines}
REAL SEARCH PHRASES (raw material for keywords): {", ".join(keywords)}
MOST USED TAGS: {", ".join(t for t, _ in tags.most_common(MAX_TAGS))}"""
