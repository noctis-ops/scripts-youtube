# -*- coding: utf-8 -*-
"""
Auto-Ranking Viral Factory (Split + Sort + Hook + Title + CapCut Build + Auto-Export)
====================================================================================
0. ينظّف كل مقاطع المجلد عبر preprocess_module إلى Clean_Ready (بلا بيانات وصفية، 60fps، سرعة 0.98).
1. يقرأ أي عدد من المقاطع (5، 10، 15، 20...) داخل مجلد الدفعة.
2. يضغط النسخ النظيفة مؤقتاً لتسريع الرفع، ويقيّمها عبر Gemini (مع peak_timestamp_sec + category + quality_score).
3. بوابة الجودة: يرفض < 70/100 إلى _Rejected، ويمنع الأفقي من #5 و #1، ثم يعيد التوزيع.
4. يقسمها إلى Part_1, Part_2... ويرتب كل جزء من #5 إلى #1.
5. يولّد Hook Teaser من المقطع #1: لقطة رد فعل تحجب السبب إن وُجدت، وإلا 2ث قبل الذروة بـ 0.2ث.
6. يكتب العناوين بمعادلات GOLD REPORT ويبني مشاريع CapCut (عربي + إنجليزي):
   [Hook 2s] -> [#5] -> [#4] -> [#3] -> [#2] -> [#1] مع عد تنازلي 3-2-1 + whoosh + مؤثرات _SFX
   + تعليق صوتي وكابشن كلمة بكلمة وملف srt عبر voice_module.
   المبادئ وبيانات القنوات تدخل البرومبت عبر skill_module، والمؤثرات تُختار عبر sfx_module.
7. يفتح CapCut تلقائياً ويصدّر كل مشروع بجودة 1080p 60fps (اختياري/آلي).
"""
from __future__ import annotations
import copy
import csv
import io
import ctypes
import difflib
from fractions import Fraction
import inspect
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from export_check import report as report_export
from preprocess_module import clean_batch, list_mp4s
from sfx_module import MOMENT_WORDS, find_sfx_dir, index_sfx, normalize_cues, plan_sfx
from skill_module import load_channel_skill, load_principles
from voice_module import captions, duck_clip, music_bed, schedule, srt_text, synthesize
# ---------------------------------------------------------------------------
# إعدادات عامة ومسارات النظام
# ---------------------------------------------------------------------------
MODEL_NAME = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
CLIP_NUMBERS = [5, 4, 3, 2, 1]
CLIPS_PER_VIDEO = 5
MAX_RETRIES = 4
GENERATION_ATTEMPTS = 3
FILE_READY_TIMEOUT = 300
OUTPUT_FILENAME = "titles.txt"
ENABLE_COMPRESSION = True
# مجلد التصدير الافتراضي؛ يمكن تغييره عبر تمرير Path مختلف للدالة.
EXPORT_TARGET_DIR = Path(r"C:\Users\Owner\Downloads\youtube")
# مسار مشاريع CapCut (مطابق لإعداداتك)
CAPCUT_DRAFTS_DIR = Path.home() / "AppData" / "Local" / "CapCut" / "User Data" / "Projects" / "com.lveditor.draft"

# ---- Hook / Gold Report / Quality Gate ----
GOLD_CATEGORIES = ("PUNCHLINE_CAPTION", "NEAR_MISS", "KARMA_JUSTICE",
                   "PHYSICAL_FAIL", "KIDS_FAMILY", "ANIMAL")
CATEGORY_HASHTAG_HINTS = {
    "PUNCHLINE_CAPTION": "#funny #comedy",
    "NEAR_MISS": "#closecall #nearmiss",
    "KARMA_JUSTICE": "#karma #instantkarma",
    "PHYSICAL_FAIL": "#fails #epicfail",
    "KIDS_FAMILY": "#kids #family",
    "ANIMAL": "#animals #funnyanimals",
}
MIN_QUALITY_SCORE = 0   # بوابة الجودة ملغاة: المستخدم يختار المقاطع الخمسة بنفسه فلا يُستبعد أي مقطع (ارفعها يدوياً لإعادة التفعيل)
REJECTED_DIRNAME = "_Rejected"
ORIGINALS_DIRNAME = "_Originals"   # أصول المقاطع المستخدمة، حتى لا يعاد استخدامها في التشغيل التالي

HOOK_FILENAME = "hook_teaser.mp4"
HOOK_TEXT = {"en": "Wait for #1 👀", "ar": "انتظر المركز الأول 👀"}
# الهوك الآن = لقطة الإعادة البطيئة نفسها (آخر 0.8s من #1 بسرعة 0.75x ≈1.07s)؛ انظر build_hook_teaser
# الثوابت المرجعية: REPLAY_SRC_US / REPLAY_SPEED / REPLAY_US (أدناه)
HOOK_LINE_MAX_WORDS = 4
WHOOSH_FILENAME = "whoosh.mp3"   # داخل _Templates

# ---- مؤثرات _SFX في CapCut ----
SFX_VOLUME = 0.8
SFX_MAX_SEC = 4.0                # الأصوات الأطول تُقص مع تلاشٍ
SFX_MIN_SEC = 0.2
SFX_FADE_OUT_SEC = 0.25

# ---- حقول النشر الإضافية ----
KEYWORDS_MAX_CHARS = 480         # حد يوتيوب 500 حرف لمجموع الكلمات المفتاحية

# ---- التعليق الصوتي والكابشن ----
VOICE_MAX_WORDS = 10             # المطلوب من Gemini
VOICE_HARD_MAX_WORDS = 12        # أطول من هذا يُحذف؛ السماح بكلمتين يمنع خسارة سطر جيد
VOICE_MIN_WORDS = 5
VOICE_WORDS_PER_SEC = {"en": 2.7, "ar": 2.2}
VOICE_VOLUME = 1.0               # الملف نفسه مضبوط على ذروة -4dB
CAPTION_Y = -0.34                # أسفل منتصف الشاشة: القائمة والتعليقات تشغل المنتصف نفسه
CAPTION_SIZE = 14
CAPTION_COLOR = [1.0, 0.7607843279838562, 0.10196078568696976]   # ذهبي القالب، ليتميز عن التعليقات البيضاء

# ---- هوية القناة والاحتفاظ (لا مدة إجبارية للفيديو: كل مقطع بطوله الطبيعي) ----
POST_TITLE_MAX_CHARS = 40        # صيغة العنوان الإنجليزي الموحدة
MAIN_TITLE_FIT_CHARS = 13        # أطول سطر عنوان داخل الفيديو عند حجم القالب الكامل؛ ما زاد يُصغَّر خطه
DESC_MAX_CHARS = 125             # الوصف كله قبل الهاشتاقات
SAFETY_NOTES = {"en": "Safety note: Do not try to copy the moments in this video.",
                "ar": "تنبيه السلامة: لا تحاول تقليد اللحظات في هذا الفيديو."}
PINNED_FALLBACK = {"en": "Be honest: does number 2 actually beat number 1, or is the crown safe? 👑",
                   "ar": "بصراحة: هل الثاني يستاهل يتقدم على الأول؟ 👑"}
ZOOM_END_SEC = 2.5               # التقريب السلس في أول ثوانٍ من كل لقطة
ZOOM_TO_SCALE = 1.15             # من 100% إلى 115%
REPLAY_SRC_US = 800_000          # آخر 0.8 ثانية من اللقطة تُعاد...
REPLAY_SPEED = 0.75              # ...بسرعة 0.75x مع تقريب على مركز الحركة
REPLAY_US = int(REPLAY_SRC_US / REPLAY_SPEED)
SCORE_CARD_OFFSET_US = 2_500_000
SCORE_CARD_DUR_US = 1_200_000
SCORE_CARD_X, SCORE_CARD_Y = 0.58, 0.78   # الزاوية العلوية اليمنى
LOOP_TAIL_US = 500_000           # آخر نصف ثانية: إطارات بداية الهوك لربط الحلقة

GOLD_REPORT_PATH = Path(os.environ.get(
    "GOLD_REPORT_PATH", Path(__file__).resolve().parent / "GOLD_REPORT.json"))

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass
# ---------------------------------------------------------------------------
# مساعدات الطباعة
# ---------------------------------------------------------------------------
def log(msg: str = "") -> None:
    print(msg, flush=True)
def fail(msg: str, code: int = 1) -> "None":
    log(f"\n[X] {msg}")
    pause_and_exit(code)
def pause_and_exit(code: int = 0) -> "None":
    try:
        input("\nاضغط Enter للخروج...")
    except (EOFError, KeyboardInterrupt):
        pass
    sys.exit(code)
# ---------------------------------------------------------------------------
# أدوات الفيديو (الضغط + قياس المدة بالميكروثانية)
# ---------------------------------------------------------------------------
def get_video_info(video_path: Path) -> tuple[int, int, int]:
    """يقيس مدة الفيديو بالميكروثانية وأبعاده (العرض والارتفاع) بدقة via ffprobe."""
    if shutil.which("ffprobe"):
        cmd = [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration:format=duration",
            "-of", "json",
            str(video_path),
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, check=True)
            info = json.loads(res.stdout)
            streams = info.get("streams", [{}])
            # مدة الصورة نفسها: الصوت قد يكون أطول، فيبقى ذيل بلا إطارات على التايم لاين
            dur_sec = float(streams[0].get("duration") or info["format"]["duration"])
            w = int(streams[0].get("width", 1080))
            h = int(streams[0].get("height", 1920))
            return int(round(dur_sec * 1_000_000)), w, h
        except Exception:
            pass
    return 4_000_000, 1080, 1920
def get_media_duration_us(path: Path) -> int:
    """مدة أي ملف وسائط (mp3 مثلاً) بالميكروثانية؛ 0 عند الفشل."""
    if not shutil.which("ffprobe") or not path.is_file():
        return 0
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration",
           "-of", "default=nw=1:nk=1", str(path)]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
        return int(round(float(out) * 1_000_000))
    except Exception:
        return 0
def probe_clip_meta(path: Path) -> dict:
    """مدة واتجاه العرض الفعلي (مع احتساب تدوير الجوال 90/270)."""
    meta = {"duration_sec": None, "width": 0, "height": 0, "horizontal": False}
    if not shutil.which("ffprobe"):
        return meta
    cmd = ["ffprobe", "-v", "error", "-select_streams", "v:0",
           "-show_streams", "-show_format", "-of", "json", str(path)]
    try:
        info = json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)
        st = (info.get("streams") or [{}])[0]
        w, h = int(st.get("width", 0)), int(st.get("height", 0))
        rot = (st.get("tags") or {}).get("rotate")
        for sd in st.get("side_data_list") or []:
            if isinstance(sd, dict) and "rotation" in sd:
                rot = sd["rotation"]
        if rot is not None and abs(int(float(rot))) % 180 == 90:
            w, h = h, w
        meta.update(duration_sec=float(info["format"]["duration"]),
                    width=w, height=h, horizontal=w > h)
    except Exception:
        pass
    return meta
def compress_video_for_ai(src_path: Path, temp_dir: Path, index: int) -> Path:
    """يضغط الفيديو بدقة 360p لتسريع الرفع دون المساس بالملف الأصلي."""
    if not ENABLE_COMPRESSION or not shutil.which("ffmpeg"):
        return src_path
    dst_path = temp_dir / f"comp_{index}.mp4"
    cmd = [
        "ffmpeg", "-y", "-threads", "2", "-i", str(src_path),
        "-vf", "scale=-2:360",
        "-r", "15",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "32",
        "-c:a", "aac", "-b:a", "48k",
        str(dst_path),
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        if dst_path.is_file() and dst_path.stat().st_size > 0:
            orig_mb = src_path.stat().st_size / (1024 * 1024)
            comp_mb = dst_path.stat().st_size / (1024 * 1024)
            log(f"    [ضغط سريع] {src_path.name}: {orig_mb:.1f}MB -> {comp_mb:.1f}MB")
            return dst_path
    except Exception:
        pass
    return src_path
# ---------------------------------------------------------------------------
# وحدة الهوك البطيء (لقطة الإعادة البطيئة من 1.mp4 بسرعة 0.75x)
# ---------------------------------------------------------------------------
def _render_slowmo_hook(src: Path, out: Path, start: float, span: float) -> bool:
    """يقصّ span ثانية من src ويبطئها بسرعة الإعادة البطيئة (0.75x) بصيغة 1080x1920@60.
    الهوك = لقطة الإعادة نفسها: نفس النافذة والسرعة، فيُفتح الفيديو على وجه الصدمة."""
    if span <= 0 or not shutil.which("ffmpeg"):
        return False
    has_audio = False
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0",
                            "-show_entries", "stream=index", "-of", "csv=p=0", str(src)],
                           capture_output=True, text=True, timeout=25)
        has_audio = p.returncode == 0 and bool(p.stdout.strip())
    except Exception:
        has_audio = False
    # -t قبل -i عمداً: يحدّ مصدر القراءة بـspan قبل إبطاء setpts (لو بقي بعد -i لحدّ المخرج المُبطأ وقصّ ذيل اللقطة)
    cmd = ["ffmpeg", "-y", "-ss", f"{start:.3f}", "-t", f"{span:.3f}", "-i", str(src),
           "-vf", "scale=1080:1920:force_original_aspect_ratio=decrease,"
                  "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:black,setsar=1,fps=60,"
                  f"setpts={1.0 / REPLAY_SPEED:.6f}*PTS",
           "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"]
    cmd += (["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-af", f"atempo={REPLAY_SPEED}"]
            if has_audio else ["-an"])
    cmd += [str(out)]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return out.is_file() and out.stat().st_size > 0
    except Exception:
        return False
def _hook_is_valid(path: Path) -> bool:
    probe = _read_mp4_probe(path)
    return bool(probe and 1.0 <= probe["duration"] <= REPLAY_US / 1_000_000 + 0.6)
def build_hook_teaser(part_folder: Path, peak_hint: float | None,
                      part: dict | None = None) -> Path | None:
    """يولّد hook_teaser.mp4 = لقطة الإعادة البطيئة نفسها من 1.mp4 (نافذة 0.8s بسرعة 0.75x ≈1.07s).
    المرساة: نهاية الملف إن كان الحدث قريباً من النهاية (near_end)، وإلا لحظة الحدث نفسها
    [event−0.8s : event] كي لا يلتقط ذيلاً فارغاً. None = بدون هوك.
    بقية خط التجميع (lead/العدّاد النصي/ذيل الـLoop) لا يتغير ويعمل على الملف الناتج كما هو."""
    clip1 = part_folder / "1.mp4"
    out = part_folder / HOOK_FILENAME
    if not clip1.is_file():
        return None
    if not shutil.which("ffprobe"):
        log("    ! ffprobe غير موجود؛ تخطّي الهوك.")
        return None
    if part is not None:
        peak_hint = part.setdefault("hook_peak_gemini", peak_hint)

    clip_sec = get_video_info(clip1)[0] / 1_000_000
    span = REPLAY_SRC_US / 1_000_000
    # لحظة الحدث من تحليل المحلل (event_sec[1])، وإلا من تقدير الذروة +0.5s كما في event_second
    events = (part or {}).get("event_sec") or {}
    ev = events.get(1, events.get("1"))
    try:
        ev = float(ev) if ev is not None else None
        if ev is not None and not math.isfinite(ev):
            ev = None
    except (TypeError, ValueError):
        ev = None
    if ev is None and peak_hint is not None:
        try:
            hint = float(peak_hint)
            ev = hint + 0.5 if math.isfinite(hint) and 0 < hint <= clip_sec else None
        except (TypeError, ValueError):
            ev = None
    # نفس نافذة إعادة المركز الأول حرفياً عبر _replay_plan — مصدر حقيقة واحد للطرفين فلا يفترقان أبداً
    _near_end = ev is None or ev >= clip_sec - 1.2
    _on, _start_us = _replay_plan(1, int(round(clip_sec * 1_000_000)), ev)
    start = _start_us / 1_000_000
    anchor_end = start + span
    anchor_src = "slowmo-tail" if _near_end else "slowmo-event"
    out.unlink(missing_ok=True)
    if _render_slowmo_hook(clip1, out, start, span) and _hook_is_valid(out):
        if part is not None:
            part.update(hook_peak_sec=round(anchor_end, 2),
                        hook_peak_source=f"{anchor_src}@{anchor_end:.2f}s")
        log(f"    [Hook] هوك بطيء ({anchor_src}): {start:.2f}s → {anchor_end:.2f}s من 1.mp4 بسرعة {REPLAY_SPEED}x (نفس لقطة الإعادة)")
        return out
    out.unlink(missing_ok=True)
    log("    ! تعذّر توليد الهوك البطيء؛ سيُبنى المشروع بدونه.")
    return None

# ---------------------------------------------------------------------------
# محرك بناء مشاريع CapCut (ضبط التايم لاين والألوان والنصوص رياضياً)
# ---------------------------------------------------------------------------
def _capcut_range_len(text: str) -> int:
    """يعيد طول النص بوحدات UTF-16، كما تستخدمه عادةً واجهات JavaScript."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2
def _valid_capcut_range(start: int, end: int, total: int) -> bool:
    """يتحقق من أن مدى التنسيق غير سالب ولا يتجاوز طول النص بوحدات UTF-16."""
    return 0 <= start <= end <= total
def update_capcut_rich_text(text_mat: dict, new_text: str, is_main_title: bool = False) -> None:
    """يحدّث نص CapCut ويطبّق التنسيق مع حساب النطاقات بوحدات UTF-16 وتلوين & أو الكلمة الأخيرة بالذهبي."""
    try:
        content_obj = json.loads(text_mat["content"])
        if not isinstance(content_obj, dict):
            raise TypeError("محتوى النص ليس كائناً JSON")
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        content_obj = {"text": new_text, "styles": []}
    styles = content_obj.get("styles", [])
    if not isinstance(styles, list):
        styles = []
    if is_main_title:
        words = new_text.split()
        # تقسيم العنوان إلى سطرين: أول كلمتين في السطر الأول والباقي في السطر الثاني.
        if len(words) >= 3:
            formatted_text = f"{' '.join(words[:2])}\n{' '.join(words[2:])}"
        else:
            formatted_text = new_text
        content_obj["text"] = formatted_text
        total_len = _capcut_range_len(formatted_text)
        if styles and len(words) >= 2 and isinstance(styles[0], dict):
            orange_style = copy.deepcopy(styles[0])
            white_style = copy.deepcopy(
                styles[1] if len(styles) > 1 and isinstance(styles[1], dict) else styles[0]
            )
            w_solid = white_style.setdefault("fill", {}).setdefault("content", {}).setdefault("solid", {})
            w_solid["color"] = [1, 1, 1]
            # سحب اللون الذهبي من نمط القالب الثالث (styles[2]) أو تعيين #FFC21A افتراضياً
            if len(styles) > 2 and isinstance(styles[2], dict):
                gold_style = copy.deepcopy(styles[2])
            else:
                gold_style = copy.deepcopy(styles[0])
                g_solid = gold_style.setdefault("fill", {}).setdefault("content", {}).setdefault("solid", {})
                g_solid["color"] = [1.0, 0.7607843279838562, 0.10196078568696976]
            first_word_end = _capcut_range_len(words[0])
            amp_char_idx = formatted_text.find("&")
            if amp_char_idx != -1:
                # إذا وُجدت علامة & نلوّن الكلمة الأولى بالبرتقالي وعلامة & بالذهبي
                amp_start = _capcut_range_len(formatted_text[:amp_char_idx])
                amp_end = amp_start + _capcut_range_len("&")
                ranges = [
                    (0, first_word_end),
                    (first_word_end, amp_start),
                    (amp_start, amp_end),
                    (amp_end, total_len),
                ]
                if all(_valid_capcut_range(a, b, total_len) for a, b in ranges):
                    style_map = [orange_style, white_style, gold_style, white_style]
                    styled_segments = []
                    for idx, r in enumerate(ranges):
                        seg_style = copy.deepcopy(style_map[idx])
                        seg_style["range"] = list(r)
                        styled_segments.append(seg_style)
                    content_obj["styles"] = styled_segments
                else:
                    base_style = copy.deepcopy(styles[0])
                    base_style["range"] = [0, total_len]
                    content_obj["styles"] = [base_style]
            else:
                # إذا لم توجد & نلوّن الكلمة الأولى بالبرتقالي والكلمة الأخيرة بالذهبي
                last_word_len = _capcut_range_len(words[-1])
                last_word_start = total_len - last_word_len
                ranges = [
                    (0, first_word_end),
                    (first_word_end, last_word_start),
                    (last_word_start, total_len),
                ]
                if all(_valid_capcut_range(a, b, total_len) for a, b in ranges):
                    s1 = copy.deepcopy(orange_style)
                    s1["range"] = list(ranges[0])
                    s2 = copy.deepcopy(white_style)
                    s2["range"] = list(ranges[1])
                    s3 = copy.deepcopy(gold_style)
                    s3["range"] = list(ranges[2])
                    content_obj["styles"] = [s1, s2, s3]
                else:
                    log("    [تنبيه] تعذّر حساب نطاقات عنوان CapCut بأمان؛ استُخدم تنسيق موحّد.")
                    base_style = copy.deepcopy(styles[0])
                    base_style["range"] = [0, total_len]
                    content_obj["styles"] = [base_style]
        elif styles and isinstance(styles[0], dict):
            base_style = copy.deepcopy(styles[0])
            base_style["range"] = [0, total_len]
            content_obj["styles"] = [base_style]
    else:
        content_obj["text"] = new_text
        total_len = _capcut_range_len(new_text)
        if styles and isinstance(styles[0], dict):
            base_style = copy.deepcopy(styles[0])
            base_style["range"] = [0, total_len]
            content_obj["styles"] = [base_style]
    if is_main_title:
        # ملاءمة العنوان الكامل لعنوان النشر داخل الشاشة: تصغير الخط عند طول السطر
        _longest = max((len(x) for x in str(content_obj.get("text", "")).split("\n")), default=0)
        if _longest > MAIN_TITLE_FIT_CHARS:
            _scale = max(0.55, MAIN_TITLE_FIT_CHARS / _longest)
            for _s in content_obj.get("styles") or []:
                if isinstance(_s, dict) and isinstance(_s.get("size"), (int, float)):
                    _s["size"] = round(float(_s["size"]) * _scale, 2)
            if isinstance(text_mat.get("font_size"), (int, float)):
                text_mat["font_size"] = round(float(text_mat["font_size"]) * _scale, 2)
    text_mat["content"] = json.dumps(content_obj, ensure_ascii=False)
def _new_id() -> str:
    return str(uuid.uuid4()).upper()
def _clone_material(draft: dict, category: str, material_id: str) -> dict | None:
    """ينسخ مادة (فيديو/نص/صوت) بمعرّف جديد ويضيفها لنفس القائمة."""
    items = draft["materials"].get(category)
    if not isinstance(items, list):
        return None
    src = next((m for m in items if isinstance(m, dict) and m.get("id") == material_id), None)
    if src is None:
        return None
    clone = copy.deepcopy(src)
    clone["id"] = _new_id()
    items.append(clone)
    return clone
def _clone_segment(draft: dict, seg: dict) -> dict:
    """ينسخ الـ segment مع نسخ كل المواد المرتبطة به (speeds, canvases...) بمعرّفات جديدة."""
    new_seg = copy.deepcopy(seg)
    new_seg["id"] = _new_id()
    refs = []
    for ref_id in seg.get("extra_material_refs") or []:
        new_ref = ref_id
        for category, items in draft["materials"].items():
            if isinstance(items, list) and any(isinstance(m, dict) and m.get("id") == ref_id for m in items):
                clone = _clone_material(draft, category, ref_id)
                if clone:
                    new_ref = clone["id"]
                break
        refs.append(new_ref)
    new_seg["extra_material_refs"] = refs
    return new_seg
def _zoom_keyframes(seg_dur_us: int, from_scale: float = 1.0, to_scale: float = ZOOM_TO_SCALE,
                    end_us: int | None = None) -> list[dict]:
    """مفاتيح تقريب سلس (common_keyframes): من from_scale إلى to_scale خلال أول ZOOM_END_SEC."""
    def kf(offset: int, value: float) -> dict:
        return {"id": _new_id(), "curveType": "Smooth", "graphID": "",
                "left_control": {"x": 0.0, "y": 0.0}, "right_control": {"x": 0.0, "y": 0.0},
                "time_offset": int(offset), "values": [float(value)]}
    end = int(ZOOM_END_SEC * 1_000_000) if end_us is None else int(end_us)
    end = max(1, min(end, int(seg_dur_us)))
    return [{"id": _new_id(), "keyframe_list": [kf(0, from_scale), kf(end, to_scale)],
             "material_id": "", "property_type": "UNIFORM_SCALE"}]
def _new_track_like(base_track: dict, segments: list[dict]) -> dict:
    track = {k: copy.deepcopy(v) for k, v in base_track.items() if k != "segments"}
    track["id"] = _new_id()
    track["segments"] = segments
    return track
def _local_audio_material(draft: dict, base_id: str, path: Path, name: str, full: int) -> dict | None:
    """مادة صوت لملف محلي بهوية مستقلة، حتى لا يربطها CapCut بأغنية القالب."""
    mat = _clone_material(draft, "audios", base_id)
    if mat is not None:
        mat.update(type="extract_music", category_name="local", category_id="", name=name,
                   path=str(path.resolve()).replace("\\", "/"), duration=full, wave_points=[],
                   local_material_id=mat["id"], music_id=mat["id"], effect_id="", formula_id="")
    return mat
def _sound_segment(draft: dict, base_seg: dict, path: Path, name: str, full: int,
                   offset: int, start: int, dur: int, volume: float) -> dict | None:
    """segment صوتي بشكل segment الموسيقى دون خصائصها: التلاشي والإيقاع ومفاتيح المستوى تخص الأغنية."""
    keep = {m.get("id") for cat in ("speeds", "sound_channel_mappings", "placeholder_infos", "vocal_separations")
            for m in draft["materials"].get(cat) or [] if isinstance(m, dict)}
    mat = _local_audio_material(draft, base_seg["material_id"], path, name, full)
    if mat is None:
        return None
    seg = _clone_segment(draft, {**base_seg, "common_keyframes": [], "keyframe_refs": [], "speed": 1.0,
                                 "volume": volume, "last_nonzero_volume": volume, "extra_material_refs": [
                                     x for x in base_seg.get("extra_material_refs") or [] if x in keep]})
    for speed in draft["materials"].get("speeds") or []:
        if speed.get("id") in seg["extra_material_refs"]:
            speed.update(speed=1.0, mode=0, curve_speed=None)
    seg.update(material_id=mat["id"], source_timerange={"start": offset, "duration": dur},
               target_timerange={"start": start, "duration": dur})
    return seg
def build_sfx_segments(draft: dict, base_seg: dict, plan: list[dict],
                       clip_windows: dict[int, tuple[int, int]], gap_dur: int, voice_starts: list[int]) -> list[dict]:
    """يحوّل sfx_plan إلى segments صوتية غير متداخلة على التايم لاين النهائي."""
    cues = sorted(((clip_windows[c["rank"]][0] + int(c["time"] * 1_000_000), c) for c in plan), key=lambda x: x[0])
    segments: list[dict] = []
    for i, (start, cue) in enumerate(cues):
        full, offset = int(cue["full_sec"] * 1_000_000), int(cue["lead_in_sec"] * 1_000_000)
        win_start, win_dur = clip_windows[cue["rank"]]
        limit = win_start + win_dur + gap_dur                  # لا يمتد إلى المقطع التالي
        if i + 1 < len(cues):
            limit = min(limit, cues[i + 1][0])                 # segments المسار الواحد لا تتداخل
        limit = min([limit, *(v for v in voice_starts if v > start)])     # ولا يغطي كلام المعلق
        dur = min(full - offset, int(SFX_MAX_SEC * 1_000_000), limit - start)
        if dur < SFX_MIN_SEC * 1_000_000:
            log(f"    ! تخطّي المؤثر {cue['name']} (#{cue['rank']}): لا يتسع له الوقت المتبقي")
            continue
        seg = _sound_segment(draft, base_seg, cue["path"], cue["name"], full, offset, start, dur, SFX_VOLUME)
        if seg is None:
            return segments
        if dur < full - offset:                                # قُصّ قبل نهايته: تلاشٍ بدل القطع الحاد
            fade = {"id": _new_id(), "fade_in_duration": 0, "fade_type": 0, "type": "audio_fade",
                    "fade_out_duration": min(int(SFX_FADE_OUT_SEC * 1_000_000), dur // 2)}
            draft["materials"].setdefault("audio_fades", []).append(fade)
            seg["extra_material_refs"].append(fade["id"])
        segments.append(seg)
    return segments
CAPTION_LANGUAGES = {"en": "en-US", "ar": "ar-EG"}   # أسماء اللغات كما يكتبها CapCut في مواد الترجمة


def build_caption_segments(draft: dict, base_seg: dict, items: list[dict], lang: str = "en") -> list[dict]:
    """كابشن التعليق الصوتي كترجمة رسمية (مسارها يُعلَّم flag=1 في الموقع المستدعي)،
    بخط تعليقات القالب، في وسط العرض. سطر الهوك مستثنى: نصه معروض أصلاً.

    البنية مأخوذة من مسودة CapCut حقيقية فيها ترجمة معروفة: مادة type=subtitle مع
    add_type=1 وrecognize_task_id وrecognize_text وlanguage وgroup_id، ومهمة واحدة
    type=10 في config.subtitle_taskinfo تربط الأسطر كلها. بدونها يعامل CapCut المقاطع
    كنصوص عادية، وعند تطبيق قالب Captions يستبدل نصها بعينة القالب الافتراضية.
    """
    language = CAPTION_LANGUAGES.get(lang, "en-US")
    task_id = f"{uuid.uuid4().hex[:24]}_0_0"
    group_id = f"{language}_{int(time.time() * 1000)}"
    config = draft.setdefault("config", {})
    tasks = config.setdefault("subtitle_taskinfo", []) or []
    if not any(isinstance(t, dict) and t.get("id") == task_id for t in tasks):
        tasks.append({"id": task_id, "type": 10, "language": language, "content": "",
                      "remove_invalid_task_id": "", "ai_accurate_recognize_enable": False,
                      "supplies_commit_id": "", "is_local_asr": False})
    config["subtitle_taskinfo"] = tasks
    segments: list[dict] = []
    for cap in captions([i for i in items if i["key"] != "hook"]):
        mat = _clone_material(draft, "texts", base_seg["material_id"])
        if mat is None:
            break
        update_capcut_rich_text(mat, cap["text"])
        content = json.loads(mat["content"])
        for style in content["styles"]:
            style["size"] = CAPTION_SIZE
            style.setdefault("fill", {}).setdefault("content", {})["solid"] = {"color": CAPTION_COLOR}
        # العرض الثابت يخص تعليقات القالب؛ بدونه لا ينكسر الكابشن إلى سطرين
        mat.update(content=json.dumps(content, ensure_ascii=False), font_size=float(CAPTION_SIZE), alignment=1,
                   fixed_width=-1.0, fixed_height=-1.0,
                   text_color="#" + "".join(f"{round(c * 255):02X}" for c in CAPTION_COLOR))
        # علامات الترجمة الرسمية: هي ما يجعل CapCut يعرض قوالب Captions على هذه الأسطر
        # ويقرأ منها نصها الحقيقي عند تطبيقه (pyJianYingDraft #148 وcapcut-cli). لا تغير الشكل.
        cti = mat.get("caption_template_info") or {}
        cti.update({"category_id": "", "category_name": "", "effect_id": "", "is_new": False, "resource_id": ""})
        mat.update(type="subtitle", sub_type=1, add_type=1, caption_template_info=cti,
                   recognize_task_id=task_id, recognize_text=cap["text"], language=language,
                   group_id=group_id, subtitle_keywords={"range": []})
        seg = _clone_segment(draft, base_seg)
        start = int(cap["start"] * 1_000_000)
        if segments:                                           # تقريب الأزمنة لا يصنع تداخلاً
            prev = segments[-1]["target_timerange"]
            start = max(start, prev["start"] + prev["duration"])
        duration = max(1, int(cap["end"] * 1_000_000) - start)
        seg.update(material_id=mat["id"], target_timerange={"start": start, "duration": duration})
        seg["clip"]["transform"] = {"x": 0.0, "y": CAPTION_Y}
        # توقيت كل كلمة نسبةً لبداية مقطعها (ميكروثانية): منه يبني CapCut إبراز الكلمات في القوالب
        starts, ends, words_text, floor = [], [], [], 0
        for w in cap.get("words") or []:
            s = min(max(int(round((w["start"] - cap["start"]) * 1_000_000)), floor), duration - 1)
            e = min(max(int(round((w["end"] - cap["start"]) * 1_000_000)), s + 1), duration)
            starts.append(s); ends.append(e); words_text.append(w["text"]); floor = e
        mat["words"] = {"start_time": starts, "end_time": ends, "text": words_text}
        mat["current_words"] = {"start_time": list(starts), "end_time": list(ends), "text": list(words_text)}
        segments.append(seg)
    return segments
def _segment_refs(draft: dict) -> set[str]:
    """معرّفات كل المواد التي يستخدمها التايم لاين الآن."""
    return {ref for t in draft["tracks"] for s in t["segments"]
            for ref in [s["material_id"], *(s.get("extra_material_refs") or [])]}
def _retime_template_sounds(draft: dict, tracks: list[dict], old_starts: dict[int, int],
                            clip_windows: dict[int, tuple[int, int]], total: int) -> None:
    """ينقل أصوات القالب الثابتة (صوت دخول #5 و#1...) مع بداية المقطع الأقرب إليها."""
    materials = {m["id"]: m for m in draft["materials"].get("audios") or []}
    for track in tracks:
        kept = []
        for seg in sorted(track["segments"], key=lambda s: s["target_timerange"]["start"]):
            tr = seg["target_timerange"]
            rank = min(old_starts, key=lambda k: abs(tr["start"] - old_starts[k]))
            start = max(0, clip_windows[rank][0] + tr["start"] - old_starts[rank])
            floor = kept[-1]["target_timerange"]["start"] + kept[-1]["target_timerange"]["duration"] if kept else 0
            if start < floor or start + tr["duration"] > total:
                name = (materials.get(seg["material_id"]) or {}).get("name", "")
                log(f"    ! تخطّي صوت القالب {name} (#{rank}): لا يتسع له التايم لاين الجديد")
                continue
            tr["start"] = start
            kept.append(seg)
        track["segments"] = kept
def _warn_missing_media(draft: dict) -> None:
    """ينبّه قبل فتح CapCut إن كان المشروع يشير إلى ملف غير موجود على الجهاز."""
    paths = {m.get("path") or "" for cat in ("videos", "audios", "transitions")
             for m in draft["materials"].get(cat) or []}
    for path in sorted(x for x in paths if x and not x.startswith("##") and not Path(x).exists()):
        log(f"    ! ملف يستخدمه القالب غير موجود (سيظهر Media Not Found في CapCut): {path}")
def _replay_plan(rank: int, dur_us: int, ev) -> tuple[bool, int]:
    """خطة الإعادة البطيئة لمركز واحد: (تُصنع الإعادة؟, بداية نافذة المصدر بالميكروثانية).
    #5–#2 كما هي تماماً: ذيل الملف فقط إن كان الحدث قريباً من النهاية (near_end).
    #1 إجبارياً دائماً: ذيل الملف إن كان الحدث قرب النهاية، وإلا نافذة 0.8s تنتهي عند لحظة الحدث
    [event−0.8s : event] — وهي نافذة الهوك الافتتاحي نفسها في build_hook_teaser فيتطابق الطرفان دائماً."""
    min_dur = REPLAY_SRC_US if rank == 1 else REPLAY_SRC_US + 500_000
    if dur_us <= min_dur:
        return False, max(0, dur_us - REPLAY_SRC_US)
    near_end = ev is None or ev >= dur_us / 1_000_000 - 1.2
    if rank == 1 and not near_end:
        return True, max(0, int(ev * 1_000_000) - REPLAY_SRC_US)
    return near_end or rank == 1, dur_us - REPLAY_SRC_US


def build_capcut_project(
    template_dir: Path,
    project_name: str,
    part_folder: Path,
    part_data: dict,
    lang: str,
    black_gap_path: Path,
    hook_path: Path | None = None,
    whoosh_path: Path | None = None,
) -> Path | None:
    """ينسخ القالب مع الحفاظ على توقيعه الأمني ويحدّث الفيديوهات والنصوص والمدد،
    مع إدراج Hook Teaser (+ نص + whoosh) في بداية التايم لاين."""
    if not template_dir.is_dir() or not CAPCUT_DRAFTS_DIR.is_dir():
        log(f"    ! تعذّر العثور على القالب ({template_dir.name}) أو مجلد CapCut.")
        return None
    dest_dir = CAPCUT_DRAFTS_DIR / project_name
    if dest_dir.exists():
        shutil.rmtree(dest_dir, ignore_errors=True)
    shutil.copytree(template_dir, dest_dir)
    # نحذف فقط ملفات النسخ الاحتياطي المؤقتة كي لا تسترجع البيانات القديمة
    for backup_name in ("template-2.tmp", "template.tmp", "draft_content.json.bak"):
        bp = dest_dir / backup_name
        if bp.is_file():
            bp.unlink()
    draft_file = dest_dir / "draft_content.json"
    if not draft_file.is_file():
        return None
    # ملاحظة حاسمة: نحافظ على draft["id"] الأصلي للقالب لكي يطابق crypto_key_store.dat
    draft = json.loads(draft_file.read_text(encoding="utf-8"))
    draft["name"] = project_name
    draft["fps"] = 60.0
    draft["cover"] = None          # غلاف القالب يخص فيديو سابقاً؛ لا يُورَّث للمشاريع الجديدة

    # 1. قياس مدد وأبعاد المقاطع الخمسة (5 -> 1) والفاصل الأسود والهوك
    clip_specs: dict[int, tuple[int, int, int]] = {}
    for rank in CLIP_NUMBERS:
        clip_specs[rank] = get_video_info(part_folder / f"{rank}.mp4")
    if black_gap_path.is_file():
        gap_dur, gap_w, gap_h = get_video_info(black_gap_path)
    else:
        gap_dur, gap_w, gap_h = 333333, 1080, 1920

    use_hook = bool(hook_path and hook_path.is_file())
    hook_dur = hook_w = hook_h = 0
    if use_hook:
        hook_dur, hook_w, hook_h = get_video_info(hook_path)  # type: ignore[arg-type]
    lead = (hook_dur + gap_dur) if use_hook else 0     # إزاحة كل شيء بعد الهوك

    events = part_data.get("event_sec") or {}
    replay_us: dict[int, int] = {}
    replay_src_start: dict[int, int] = {}
    for rank in CLIP_NUMBERS:
        dur = clip_specs[rank][0]
        ev = events.get(rank, events.get(str(rank)))
        _on, _start = _replay_plan(rank, dur, ev)
        replay_us[rank] = REPLAY_US if _on else 0
        replay_src_start[rank] = _start
    clip_windows: dict[int, tuple[int, int]] = {}
    cursor = lead
    for rank in CLIP_NUMBERS:
        dur = clip_specs[rank][0] + replay_us[rank]   # النافذة تشمل الإعادة البطيئة الخاطفة
        clip_windows[rank] = (cursor, dur)
        cursor += dur + gap_dur
    # آخر نصف ثانية (بدل الفاصل الأسود الأخير): إطارات بداية الهوك لربط الحلقة بلا شاشة ختام
    total_duration = cursor - gap_dur + LOOP_TAIL_US if use_hook else cursor

    # 1a. جدولة التعليق الصوتي وخفض صوت المقاطع أثناءه (نسخ بصوت معدّل؛ ملفات الجزء الأصلية لا تُمس)
    voices = schedule((part_data.get("voices") or {}).get(lang) or {},
                      {r: (a / 1e6, d / 1e6) for r, (a, d) in clip_windows.items()}, gap_dur / 1e6, hook_dur / 1e6,
                      part_data.get("sfx_plan") or [], part_data.get("event_sec") or {}, log)
    speech = [(v["start"], v["end"]) for v in voices]
    audio_dir = part_folder / f"_Audio_{lang.upper()}"
    def media_for(source: Path, start_us: int, dur_us: int) -> Path:
        a, b = start_us / 1e6, (start_us + dur_us) / 1e6
        inside = [(x - a, y - a) for x, y in speech if y > a and x < b]
        return duck_clip(source, audio_dir / source.name, inside) if inside else source
    clip_media = {r: media_for(part_folder / f"{r}.mp4", *clip_windows[r]) for r in CLIP_NUMBERS}
    if use_hook:
        hook_path = media_for(hook_path, 0, hook_dur)  # type: ignore[arg-type]

    # 1b. فصل هوك القالب إن وُجد: 12 segment = [هوك][فاصل] ثم 5 مقاطع مع فواصلها
    refs_before = _segment_refs(draft)
    hook_inserted = False
    video_track = next((t for t in draft["tracks"] if t["type"] == "video"), None)
    text_tracks = [t for t in draft["tracks"] if t["type"] == "text"]
    template_hook: list[dict] = []
    hook_text_track: dict | None = None
    old_starts: dict[int, int] = {}
    title_over_hook = False
    clip_segs = 2 * len(CLIP_NUMBERS)
    if video_track:
        segs = video_track["segments"]
        if len(segs) == clip_segs + 2:
            template_hook, video_track["segments"] = segs[:2], segs[2:]
        elif len(segs) > clip_segs:
            log(f"    ! {template_dir.name}: المسار الرئيسي فيه {len(segs)} مقطعاً؛ "
                f"المتوقع {clip_segs} أو {clip_segs + 2} مع الهوك. لم يُبنَ المشروع.")
            shutil.rmtree(dest_dir, ignore_errors=True)
            return None
        old_starts = {rank: seg["target_timerange"]["start"]
                      for rank, seg in zip(CLIP_NUMBERS, video_track["segments"][::2])}
    # قطع حاد بين كل اللقطات: نزع أي انتقالات بطيئة من مقاطع القالب قبل نسخها
    _transition_ids = {m["id"] for m in draft["materials"].get("transitions") or [] if isinstance(m, dict)}
    if _transition_ids and video_track:
        _stripped = 0
        for _seg in (template_hook + video_track["segments"]):
            _refs = _seg.get("extra_material_refs") or []
            _kept = [r for r in _refs if r not in _transition_ids]
            if len(_kept) != len(_refs):
                _seg["extra_material_refs"] = _kept
                _stripped += 1
        if _stripped:
            log(f"    [قطع حاد] أُزيلت الانتقالات البطيئة من {_stripped} مقطعاً في القالب")
    if template_hook:
        hook_end = old_starts[CLIP_NUMBERS[0]]
        hook_text_track = next((t for t in text_tracks[2 + len(CLIP_NUMBERS):] if t["segments"] and all(
            s["target_timerange"]["start"] + s["target_timerange"]["duration"] <= hook_end for s in t["segments"])), None)
        title_over_hook = bool(text_tracks and text_tracks[0]["segments"]
                               and text_tracks[0]["segments"][0]["target_timerange"]["start"] < hook_end)

    # 2. تحديث مسارات ومدد وأبعاد الفيديو
    vid_materials = {m["id"]: m for m in draft["materials"]["videos"]}
    if video_track:
        segs = video_track["segments"]
        t_pos = lead
        new_segs: list[dict] = []
        first_clip_seg = first_gap_seg = None
        for idx, rank in enumerate(CLIP_NUMBERS):
            clip_seg_idx = idx * 2
            gap_seg_idx = idx * 2 + 1
            new_vid_path = str(clip_media[rank].resolve()).replace("\\", "/")
            dur, w, h = clip_specs[rank]
            if clip_seg_idx < len(segs):
                seg = segs[clip_seg_idx]
                seg["source_timerange"] = {"start": 0, "duration": dur}
                seg["target_timerange"] = {"start": t_pos, "duration": dur}
                seg["common_keyframes"] = _zoom_keyframes(dur)   # تقريب سلس 100% -> 115% في أول 2.5 ثانية
                mat = vid_materials.get(seg["material_id"])
                if mat:
                    mat["path"] = new_vid_path
                    mat["material_name"] = f"{rank}.mp4"
                    mat["duration"] = dur
                    mat["width"] = w
                    mat["height"] = h
                new_segs.append(seg)
                if first_clip_seg is None:
                    first_clip_seg = seg
            t_pos += dur
            if replay_us.get(rank) and clip_seg_idx < len(segs):
                # إعادة خاطفة بطيئة (نافذة _replay_plan؛ للمركز الأول قد تنتهي عند لحظة الحدث لا ذيل الملف) بتقريب على مركز الحركة
                r_seg = _clone_segment(draft, seg)
                r_seg["speed"] = REPLAY_SPEED
                for _ref in r_seg.get("extra_material_refs") or []:
                    for _sp in draft["materials"].get("speeds") or []:
                        if _sp.get("id") == _ref:
                            _sp["speed"] = REPLAY_SPEED
                r_seg["source_timerange"] = {"start": replay_src_start.get(rank, dur - REPLAY_SRC_US),
                                             "duration": REPLAY_SRC_US}
                r_seg["target_timerange"] = {"start": t_pos, "duration": REPLAY_US}
                r_seg["common_keyframes"] = _zoom_keyframes(REPLAY_US, 1.15, 1.30, end_us=REPLAY_US)
                new_segs.append(r_seg)
                t_pos += REPLAY_US
            last_rank = idx == len(CLIP_NUMBERS) - 1
            if gap_seg_idx < len(segs):
                g_seg = segs[gap_seg_idx]
                g_seg["common_keyframes"] = []
                if last_rank and use_hook and hook_path is not None:
                    # ذيل الحلقة: أول نصف ثانية من لقطة الهوك بدل الفاصل الأسود الأخير (لا شاشة ختام)
                    tail_mat = _clone_material(draft, "videos", g_seg["material_id"])
                    if tail_mat is not None:
                        g_seg["material_id"] = tail_mat["id"]
                        tail_mat.update(path=str(hook_path.resolve()).replace("\\", "/"),
                                        material_name=hook_path.name, duration=hook_dur,
                                        width=hook_w, height=hook_h)
                    g_seg["source_timerange"] = {"start": 0, "duration": LOOP_TAIL_US}
                    g_seg["target_timerange"] = {"start": t_pos, "duration": LOOP_TAIL_US}
                    t_pos += LOOP_TAIL_US
                else:
                    g_seg["source_timerange"] = {"start": 0, "duration": gap_dur}
                    g_seg["target_timerange"] = {"start": t_pos, "duration": gap_dur}
                    g_mat = vid_materials.get(g_seg["material_id"])
                    if g_mat and black_gap_path.is_file():
                        g_mat["path"] = str(black_gap_path.resolve()).replace("\\", "/")
                        g_mat["duration"] = gap_dur
                        g_mat["width"] = gap_w
                        g_mat["height"] = gap_h
                    t_pos += gap_dur
                new_segs.append(g_seg)
                if first_gap_seg is None:
                    first_gap_seg = g_seg
            else:
                t_pos += LOOP_TAIL_US if last_rank and use_hook else gap_dur

        # إدراج [Hook][gap] في أول التراك: من هوك القالب نفسه، وإلا فمن المقطع الأول والفاصل
        if use_hook and first_clip_seg is not None and first_gap_seg is not None:
            base_hook, base_gap = template_hook or [first_clip_seg, first_gap_seg]
            hook_mat = _clone_material(draft, "videos", base_hook["material_id"])
            gap_mat = _clone_material(draft, "videos", first_gap_seg["material_id"])
            if hook_mat:
                hook_seg = _clone_segment(draft, base_hook)
                hook_seg["material_id"] = hook_mat["id"]
                hook_seg["source_timerange"] = {"start": 0, "duration": hook_dur}
                hook_seg["target_timerange"] = {"start": 0, "duration": hook_dur}
                hook_seg["common_keyframes"] = _zoom_keyframes(hook_dur, 1.15, 1.30, end_us=hook_dur)  # نفس تقريب الإعادة البطيئة
                hook_mat.update(path=str(hook_path.resolve()).replace("\\", "/"),  # type: ignore[union-attr]
                                material_name=hook_path.name,  # type: ignore[union-attr]
                                duration=hook_dur, width=hook_w, height=hook_h)
                gap_seg = _clone_segment(draft, base_gap)
                gap_seg["common_keyframes"] = []
                if gap_mat:
                    gap_seg["material_id"] = gap_mat["id"]
                gap_seg["source_timerange"] = {"start": 0, "duration": gap_dur}
                gap_seg["target_timerange"] = {"start": hook_dur, "duration": gap_dur}
                new_segs[0:0] = [hook_seg, gap_seg]
                hook_inserted = True
        elif use_hook:
            log("    ! القالب لا يحتوي segments كافية لإدراج الهوك.")
        video_track["segments"] = new_segs

    # 3. تحديث طبقات النصوص (العنوان + الأرقام البرتقالية + أسماء المقاطع)
    text_materials = {m["id"]: m for m in draft["materials"]["texts"]}
    _orange, _white = _main_title_parts(part_data, lang)   # العنوان داخل الفيديو = عنوان النشر كاملاً
    full_main_title = f"{_orange} {_white}".strip()
    lang_clips = part_data[lang]["clips"]
    if len(text_tracks) >= 1:
        for idx, rank in enumerate(CLIP_NUMBERS):
            if idx < len(text_tracks[0]["segments"]):
                seg = text_tracks[0]["segments"][idx]
                start_u, dur_u = clip_windows[rank]
                if idx == 0 and title_over_hook:      # القالب يعرض العنوان فوق الهوك أيضاً
                    start_u, dur_u = 0, start_u + dur_u
                seg["target_timerange"] = {"start": start_u, "duration": dur_u}
                mat = text_materials.get(seg["material_id"])
                if mat:
                    update_capcut_rich_text(mat, full_main_title, is_main_title=True)
    if len(text_tracks) >= 2:
        for idx, rank in enumerate(CLIP_NUMBERS):
            if idx < len(text_tracks[1]["segments"]):
                seg = text_tracks[1]["segments"][idx]
                start_u, dur_u = clip_windows[rank]
                seg["target_timerange"] = {"start": start_u, "duration": dur_u}
    # أثناء الهوك: القائمة الجانبية ظاهرة فارغة تماماً، ثم تمتلئ وتتلوّن مع كل مركز كما في القالب
    if hook_inserted and len(text_tracks) >= 2 and text_tracks[1]["segments"] and lead > 0:
        _src = text_tracks[1]["segments"][0]
        _blank_mat = _clone_material(draft, "texts", _src["material_id"])
        if _blank_mat is not None:
            update_capcut_rich_text(_blank_mat, " \n \n \n \n ")
            _blank_seg = _clone_segment(draft, _src)
            _blank_seg["material_id"] = _blank_mat["id"]
            _blank_seg["target_timerange"] = {"start": 0, "duration": lead}
            text_tracks[1]["segments"].insert(0, _blank_seg)
    for clip_idx, rank in enumerate(CLIP_NUMBERS):
        track_idx = clip_idx + 2
        if track_idx >= len(text_tracks):
            break
        label_str = one_line(lang_clips[str(rank)])
        active_ranks = CLIP_NUMBERS[clip_idx:]
        for seg_idx, active_r in enumerate(active_ranks):
            if seg_idx < len(text_tracks[track_idx]["segments"]):
                seg = text_tracks[track_idx]["segments"][seg_idx]
                start_u, dur_u = clip_windows[active_r]
                seg["target_timerange"] = {"start": start_u, "duration": dur_u}
                mat = text_materials.get(seg["material_id"])
                if mat:
                    update_capcut_rich_text(mat, label_str, is_main_title=False)

    # 3b. نص الهوك: في مسار نص الهوك الموجود بالقالب (بموضعه ونمطه)، وإلا فمسار جديد بنمط التعليقات
    if hook_inserted and text_tracks:
        base = hook_text_track or (text_tracks[2] if len(text_tracks) > 2 else text_tracks[-1])
        if base["segments"]:
            # الهوك البطيء خاطف (~1.07s): سطر الهوك وحده فوق لقطة الصدمة — بلا عدّاد 3-2-1
            # حتى لا يتشتت المشاهد عن وجه/لقطة الذروة (القائمة الجانبية تبقى فارغة فوقه كالمعتاد)
            src_seg = base["segments"][0]
            hook_line = part_data[lang].get("hook_line") or HOOK_TEXT[lang]
            hook_segs = []
            t_mat = _clone_material(draft, "texts", src_seg["material_id"])
            if t_mat:
                t_seg = _clone_segment(draft, src_seg)
                t_seg["material_id"] = t_mat["id"]
                t_seg["target_timerange"] = {"start": 0, "duration": hook_dur}
                update_capcut_rich_text(t_mat, hook_line, is_main_title=False)
                hook_segs.append(t_seg)
            if hook_segs and hook_text_track:
                hook_text_track["segments"] = hook_segs
            elif hook_segs:
                draft["tracks"].append(_new_track_like(base, hook_segs))
    elif hook_text_track:                              # لا هوك في هذا الجزء: لا يبقى نصه القديم
        draft["tracks"].remove(hook_text_track)

    # 3c. كابشن التعليق الصوتي: مسار ترجمة رسمي واحد (flag=1) لا طبقة نص عادية
    if voices and len(text_tracks) > 2 and text_tracks[2]["segments"]:
        caption_segs = build_caption_segments(draft, text_tracks[2]["segments"][0], voices, lang)
        if caption_segs:
            caption_track = _new_track_like(text_tracks[2], caption_segs)
            caption_track["flag"] = 1
            caption_track["name"] = "Subtitles"
            caption_track["is_default_name"] = False
            draft["tracks"].append(caption_track)

    # 3d. بطاقة التقييم: معيار اللقطة ودرجتها عند منتصف كل مقطع (زاوية الشاشة)
    score_starts: list[int] = []
    _scores = part_data.get("clip_scores") or {}
    if _scores and len(text_tracks) > 2 and text_tracks[2]["segments"]:
        _notes = part_data[lang].get("ranking_notes") or {}
        _cats = part_data.get("categories") or []
        _card_segs = []
        for _i, rank in enumerate(CLIP_NUMBERS):
            _win_start, _win_dur = clip_windows[rank]
            if _win_dur < SCORE_CARD_DUR_US:
                continue
            # معيار موحّد للفيديو كله (معيار المركز الأول أولاً)، ثم معيار اللقطة، ثم التصنيف احتياطياً
            _crit = str((_notes.get("1") or {}).get("criterion") or "").strip() \
                or str((_notes.get(str(rank)) or {}).get("criterion") or "").strip()
            if not _crit:
                _crit = re.sub(r"\s+", " ", str(_cats[_i] if _i < len(_cats) else "")).replace("_", " ").strip().title()[:18]
            if not _crit:
                _crit = "Score"
            try:
                _score_txt = f"{float(_scores.get(str(rank), _scores.get(rank, 0))):g}/10"
            except (TypeError, ValueError):
                continue
            _cmat = _clone_material(draft, "texts", text_tracks[2]["segments"][0]["material_id"])
            if _cmat is None:
                break
            update_capcut_rich_text(_cmat, f"{_crit}: {_score_txt}")
            _content = json.loads(_cmat["content"])
            for _style in _content.get("styles", []):
                _style["size"] = 8.5
            _cmat.update(content=json.dumps(_content, ensure_ascii=False), font_size=8.5, alignment=1,
                         fixed_width=-1.0, fixed_height=-1.0, sub_type=0)
            _cseg = _clone_segment(draft, text_tracks[2]["segments"][0])
            _at = _win_start + min(SCORE_CARD_OFFSET_US, _win_dur - SCORE_CARD_DUR_US)
            _cseg.update(material_id=_cmat["id"],
                         target_timerange={"start": _at, "duration": SCORE_CARD_DUR_US})
            _cseg.setdefault("clip", {})["transform"] = {"x": SCORE_CARD_X, "y": SCORE_CARD_Y}
            _card_segs.append(_cseg)
            score_starts.append(_at)
        if _card_segs:
            _card_track = _new_track_like(text_tracks[2], _card_segs)
            _card_track["flag"] = 0
            draft["tracks"].append(_card_track)

    # 4. ضبط طول الصوت الخلفي
    audio_tracks = [t for t in draft["tracks"] if t["type"] == "audio"]
    audio_track = audio_tracks[0] if audio_tracks else None
    if old_starts:
        _retime_template_sounds(draft, audio_tracks[1:], old_starts, clip_windows, total_duration)
    if audio_track and audio_track["segments"]:
        first_audio = copy.deepcopy(audio_track["segments"][0])
        audio_mat = next((m for m in draft["materials"]["audios"] if m["id"] == first_audio["material_id"]), None)
        # بداية الأغنية كما قُصّت في القالب (0.85ث)، وتُعاد من نفس النقطة عند التكرار
        audio_from = (first_audio.get("source_timerange") or {}).get("start", 0)
        audio_unit_dur = (audio_mat["duration"] if audio_mat else 17_866_666) - audio_from
        new_audio_segs = []
        a_cursor = 0
        bed = music_bed(Path(audio_mat["path"]), audio_from / 1e6, total_duration / 1e6,
                        float(first_audio.get("volume", 1.0)), speech, audio_dir / "music.wav") \
            if speech and audio_mat else None
        if bed:                       # الموسيقى نفسها بنفس مستواها، ملف واحد مخفوض أثناء الكلام
            bed_mat = _local_audio_material(draft, first_audio["material_id"], bed, bed.name, total_duration)
            bed_seg = _clone_segment(draft, first_audio)
            bed_seg.update(material_id=bed_mat["id"], source_timerange={"start": 0, "duration": total_duration},
                           target_timerange={"start": 0, "duration": total_duration})
            new_audio_segs.append(bed_seg)
            a_cursor = total_duration
        elif speech:
            log("    ! تعذّرت قراءة موسيقى القالب؛ تبقى بمستواها أثناء كلام المعلق.")
        while a_cursor < total_duration:
            rem = total_duration - a_cursor
            chunk = min(audio_unit_dur, rem)
            seg_copy = _clone_segment(draft, first_audio)
            seg_copy["source_timerange"] = {"start": audio_from, "duration": chunk}
            seg_copy["target_timerange"] = {"start": a_cursor, "duration": chunk}
            new_audio_segs.append(seg_copy)
            a_cursor += chunk
        audio_track["segments"] = new_audio_segs

        # 4b. whoosh عند كل قطع: عند الثانية 0 (الهوك) وعند بداية كل مركز، على مسار صوت مستقل
        if whoosh_path and whoosh_path.is_file():
            whoosh_full = get_media_duration_us(whoosh_path)
            w_vol = float(first_audio.get("volume", 1.0) or 1.0)
            w_starts = ([0] if hook_inserted else []) + [clip_windows[r][0] for r in CLIP_NUMBERS]
            w_segs = []
            for _at in w_starts:
                _seg = _sound_segment(draft, first_audio, whoosh_path, whoosh_path.name,
                                      whoosh_full, 0, _at, min(whoosh_full, 600_000), w_vol)
                if _seg is not None:
                    w_segs.append(_seg)
            if w_segs:
                draft["tracks"].append(_new_track_like(audio_track, w_segs))
        elif hook_inserted:
            log(f"    ! {WHOOSH_FILENAME} غير موجود في _Templates؛ الهوك بدون whoosh.")

        # 4b2. صوت خفيف (pop) مع بطاقة التقييم إن وُجد في _SFX
        if score_starts:
            _pop = None
            _sfx_dir = find_sfx_dir(part_folder.parent.parent)
            if _sfx_dir is not None:
                _pop = next((e["path"] for e in index_sfx(_sfx_dir)
                             if "pop" in str(e.get("label", "")).casefold()), None)
            if _pop is not None:
                _pop_full = get_media_duration_us(_pop)
                _pop_segs = []
                for _at in score_starts:
                    _seg = _sound_segment(draft, first_audio, _pop, _pop.name, _pop_full, 0, _at,
                                          min(_pop_full, 400_000), 0.5)
                    if _seg is not None:
                        _pop_segs.append(_seg)
                if _pop_segs:
                    draft["tracks"].append(_new_track_like(audio_track, _pop_segs))

        # 4c. مؤثرات _SFX على مسار صوت مستقل
        sfx_segs = build_sfx_segments(draft, first_audio, part_data.get("sfx_plan") or [], clip_windows, gap_dur,
                                      [int(v["start"] * 1_000_000) for v in voices])
        if sfx_segs:
            sfx_track = _new_track_like(audio_track, sfx_segs)
            sfx_track["attribute"] = 0       # لا نرث كتم مسار الموسيقى إن وُجد
            draft["tracks"].append(sfx_track)

        # 4d. التعليق الصوتي على مسار مستقل
        voice_segs = []
        for v in voices:
            start, dur = int(v["start"] * 1_000_000), int(v["duration"] * 1_000_000)
            voice_segs.append(_sound_segment(draft, first_audio, v["path"], v["path"].name, dur, 0, start,
                                             min(dur, total_duration - start), VOICE_VOLUME))
        if voice_segs:
            voice_track = _new_track_like(audio_track, voice_segs)
            voice_track["attribute"] = 0
            draft["tracks"].append(voice_track)
    elif part_data.get("sfx_plan") or voices:
        log("    ! القالب بلا مسار صوت؛ لا يمكن إدراج المؤثرات ولا التعليق الصوتي.")

    # 4e. تنظيف: مواد ما أزيل من القالب (مسارات فيديو سابق)، وترقيم المسارات كما يتوقعه CapCut
    draft["tracks"] = [t for t in draft["tracks"] if t["segments"]]
    orphaned = refs_before - _segment_refs(draft)
    for category, items in draft["materials"].items():
        if isinstance(items, list):
            draft["materials"][category] = [m for m in items
                                            if not (isinstance(m, dict) and m.get("id") in orphaned)]
    for track_no, track in enumerate(draft["tracks"]):
        for seg in track["segments"]:
            if "track_render_index" in seg:
                seg["track_render_index"] = track_no
    _warn_missing_media(draft)

    draft["duration"] = total_duration
    serialized_draft = json.dumps(draft, ensure_ascii=False)
    draft_file.write_text(serialized_draft, encoding="utf-8")

    # 5. مزامنة مجلد Timelines الداخلي بنفس الـ ID الأصلي
    timelines_dir = dest_dir / "Timelines"
    if timelines_dir.is_dir():
        for sub_draft in timelines_dir.rglob("draft_content.json"):
            sub_draft.write_text(serialized_draft, encoding="utf-8")
        for sub_tmp in timelines_dir.rglob("*.tmp"):
            sub_tmp.unlink()
    # 6. تحديث الاسم والمدة فقط في draft_meta_info.json دون المساس بـ draft_id
    meta_file = dest_dir / "draft_meta_info.json"
    if meta_file.is_file():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            meta["draft_name"] = project_name
            meta["tm_duration"] = total_duration
            meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    # 7. ملف الترجمة: بجانب مقاطع الجزء، وفي مجلد التصدير باسم الفيديو
    if voices:
        srt = srt_text(voices)
        (part_folder / f"{lang}.srt").write_text(srt, encoding="utf-8")
        if os.name == "nt" or EXPORT_TARGET_DIR.is_dir():
            try:
                EXPORT_TARGET_DIR.mkdir(parents=True, exist_ok=True)
                (EXPORT_TARGET_DIR / f"{project_name}.{lang}.srt").write_text(srt, encoding="utf-8")
            except OSError as exc:
                log(f"    ! تعذّر حفظ الترجمة في مجلد التصدير: {exc}")
        log(f"    [ترجمة] {lang}.srt")
    return dest_dir
# ---------------------------------------------------------------------------
# الأتمتة الآلية لتصدير الفيديوهات من CapCut والتحقق من ملفات MP4
# ---------------------------------------------------------------------------
def find_capcut_exe() -> Path | None:
    local = Path.home() / "AppData" / "Local" / "CapCut" / "Apps"
    if local.is_dir():
        exes = sorted(local.rglob("CapCut.exe"), reverse=True)
        if exes:
            return exes[0]
    return None
def _capcut_windows_for_pid(pid: int) -> list[int]:
    """يعيد مقابض النوافذ المرئية التابعة للعملية المحددة، عبر Win32 بأحجام مؤشرات صحيحة."""
    if os.name != "nt":
        return []
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    found: list[int] = []
    @enum_proc_type
    def callback(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            window_pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(window_pid))
            if window_pid.value == pid:
                found.append(int(hwnd))
        return True
    if not user32.EnumWindows(callback, 0):
        err = ctypes.get_last_error()
        if err:
            log(f"    ! تعذر تعداد نوافذ CapCut (WinError {err}).")
    return found
def wait_for_capcut_window(timeout_sec: int = 120) -> tuple[int, int] | None:
    """يبحث عن نافذة مرئية يملكها أي process اسمه CapCut.exe، بما في ذلك العمليات الفرعية."""
    if os.name != "nt":
        return None
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                    ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        matches: list[tuple[int, int, int]] = []
        @enum_proc_type
        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd) or user32.GetWindowTextLengthW(hwnd) <= 0:
                return True
            owner = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
            handle = kernel32.OpenProcess(0x1000, False, owner.value)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return True
            try:
                buf = ctypes.create_unicode_buffer(32768)
                size = wintypes.DWORD(len(buf))
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    if Path(buf.value).name.casefold() == "capcut.exe":
                        matches.append((user32.GetWindowTextLengthW(hwnd), owner.value, int(hwnd)))
            finally:
                kernel32.CloseHandle(handle)
            return True
        user32.EnumWindows(callback, 0)
        if matches:
            # تفضيل النافذة ذات العنوان الأطول لتجاوز نافذة splash إن وجدت.
            _, owner_pid, hwnd = max(matches)
            return owner_pid, hwnd
        time.sleep(0.5)
    return None
def focus_capcut_window(hwnd: int) -> bool:
    """يكبر النافذة المحددة ويطلب جعلها في المقدمة."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.ShowWindow(wintypes.HWND(hwnd), 3)
    return bool(user32.SetForegroundWindow(wintypes.HWND(hwnd)))
def focus_capcut_by_pid(pid: int, timeout_sec: int = 60) -> bool:
    """ينتظر نافذة العملية المحددة، ثم يكبرها ويضعها في المقدمة."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        handles = _capcut_windows_for_pid(pid)
        if handles:
            hwnd = wintypes.HWND(handles[0])
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
            if user32.SetForegroundWindow(hwnd):
                return True
        time.sleep(0.5)
    return False
def _read_mp4_probe(video_path: Path) -> dict | None:
    """يعيد بيانات ffprobe الكاملة فقط عندما يوجد مسار فيديو قابل للقراءة."""
    if not shutil.which("ffprobe") or not video_path.is_file():
        return None
    cmd = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=codec_type,width,height,avg_frame_rate,r_frame_rate:format=duration",
        "-of", "json", str(video_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout)
        streams = data.get("streams") or []
        duration = float((data.get("format") or {}).get("duration") or 0)
        if not streams or duration <= 0:
            return None
        stream = streams[0]
        if stream.get("codec_type") != "video":
            return None
        return {"duration": duration, "width": int(stream.get("width") or 0),
                "height": int(stream.get("height") or 0),
                "avg_frame_rate": stream.get("avg_frame_rate", "0/0"),
                "r_frame_rate": stream.get("r_frame_rate", "0/0")}
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError, json.JSONDecodeError):
        return None
def _frame_rate(probe: dict) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            rate = float(Fraction(str(probe.get(key, "0/0"))))
            if rate > 0:
                return rate
        except (ValueError, ZeroDivisionError, TypeError):
            continue
    return 0.0
def _validate_export_file(video_path: Path, expected_sec: float | None = None) -> tuple[bool, str]:
    """يتحقق من مدة الملف ومسار الفيديو والدقة العمودية/الأفقية ومعدل 60 إطاراً."""
    probe = _read_mp4_probe(video_path)
    if probe is None:
        return False, "ffprobe لا يستطيع قراءة ملف MP4 أو لا يجد مسار فيديو صالحاً"
    duration = probe["duration"]
    if expected_sec is not None and expected_sec > 0:
        tolerance = max(1.5, expected_sec * 0.01)
        if abs(duration - expected_sec) > tolerance:
            return False, f"المدة {duration:.2f}s لا تطابق المتوقع {expected_sec:.2f}s (سماح {tolerance:.2f}s)"
    width, height = probe["width"], probe["height"]
    if (width, height) not in ((1080, 1920), (1920, 1080)):
        return False, f"الدقة الفعلية {width}x{height}؛ المطلوب 1080x1920 أو 1920x1080"
    fps = _frame_rate(probe)
    if not 59.0 <= fps <= 60.5:
        return False, f"معدل الإطارات الفعلي {fps:.3f}fps؛ المطلوب 60fps تقريباً"
    return True, f"{width}x{height}, {fps:.3f}fps, {duration:.2f}s"
def is_export_already_valid(target_dir: Path, project_name: str, expected_sec: float | None = None) -> bool:
    path = target_dir / f"{project_name}.mp4"
    if not path.is_file() or path.stat().st_size < 100_000:
        return False
    return _validate_export_file(path, expected_sec)[0]
def wait_for_real_export(
    target_dir: Path,
    project_name: str,
    started_at: float,
    expected_sec: float | None = None,
    timeout_sec: int = 1800,
) -> tuple[bool, str]:
    """ينتظر ملفاً حديثاً ثابت الحجم، ثم يرفضه ما لم يجتز فحص ffprobe لكل الشروط."""
    path = target_dir / f"{project_name}.mp4"
    deadline = time.monotonic() + timeout_sec
    last_size: int | None = None
    stable_polls = 0
    last_reason = "لم يظهر ملف MP4 جديد في مجلد الإخراج"
    while time.monotonic() < deadline:
        try:
            if path.is_file() and path.stat().st_mtime >= started_at - 2:
                size = path.stat().st_size
                if size >= 100_000 and size == last_size:
                    stable_polls += 1
                    if stable_polls >= 4:
                        valid, reason = _validate_export_file(path, expected_sec)
                        if valid:
                            return True, reason
                        last_reason = reason
                else:
                    stable_polls = 0
                last_size = size
            else:
                last_size = None
                stable_polls = 0
        except OSError as exc:
            last_reason = f"تعذر فحص الملف مؤقتاً: {exc}"
        time.sleep(2)
    return False, f"انتهت مهلة التصدير ({timeout_sec}s): {last_reason}"
def _staging_dir() -> Path:
    return CAPCUT_DRAFTS_DIR.parent / "_Export_Staging_Temp"
def recover_export_staging() -> bool:
    """يستعيد مسودات العزل المتبقية من تشغيل سابق، ولا يستبدل مسودة موجودة."""
    staging = _staging_dir()
    if not staging.is_dir():
        return True
    clean = True
    for staged in list(staging.iterdir()):
        if not staged.is_dir():
            log(f"    ! عنصر غير معروف في مجلد العزل، تُرك دون تغيير: {staged.name}")
            clean = False
            continue
        destination = CAPCUT_DRAFTS_DIR / staged.name
        if destination.exists():
            log(f"    ! تعارض استعادة للمشروع {staged.name}: يوجد مجلد أصلي؛ تُركت نسخة العزل كما هي.")
            clean = False
            continue
        try:
            shutil.move(str(staged), str(destination))
            log(f"    [استعادة] أُعيدت المسودة العالقة: {staged.name}")
        except OSError as exc:
            log(f"    ! فشلت استعادة {staged.name}: {exc}")
            clean = False
    if clean:
        try:
            staging.rmdir()
        except OSError:
            pass
    return clean
def _restore_staged_projects(staging: Path) -> bool:
    """يعيد كل مجلد مرحّل إن لم يكن CapCut يشغّل العملية؛ لا يمحو تعارضات."""
    if not staging.is_dir():
        return True
    restored = True
    for staged in list(staging.iterdir()):
        if not staged.is_dir():
            restored = False
            continue
        destination = CAPCUT_DRAFTS_DIR / staged.name
        if destination.exists():
            log(f"    ! لم تُحذف نسخة العزل المتعارضة للمشروع {staged.name}.")
            restored = False
            continue
        try:
            shutil.move(str(staged), str(destination))
        except OSError as exc:
            log(f"    ! تعذرت استعادة {staged.name}: {exc}")
            restored = False
    if restored:
        try:
            staging.rmdir()
        except OSError:
            pass
    return restored
def _pid_is_running(pid: int) -> bool:
    """يفحص انتهاء العملية عبر handle مزامن، لا بمجرد اختفاء نافذتها."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        # ERROR_ACCESS_DENIED: نعاملها كعملية ما زالت حية حتى لا نحرك ملفاتها.
        return ctypes.get_last_error() == 5
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x00000102  # WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)
def close_capcut_gracefully(pid: int, timeout_sec: int = 45) -> bool:
    """يرسل WM_CLOSE وينتظر اختفاء النوافذ وانتهاء العملية؛ لا يستخدم taskkill /F."""
    if os.name != "nt":
        return False
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    WM_CLOSE = 0x0010
    for hwnd in _capcut_windows_for_pid(pid):
        user32.PostMessageW(wintypes.HWND(hwnd), WM_CLOSE, 0, 0)
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        if not _capcut_windows_for_pid(pid) and not _pid_is_running(pid):
            return True
        time.sleep(0.5)
    return False
def _expected_project_duration(project_dir: Path) -> float | None:
    draft_file = project_dir / "draft_content.json"
    try:
        value = float(json.loads(draft_file.read_text(encoding="utf-8")).get("duration") or 0) / 1_000_000
        return value if value > 0 else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
def _normalize_ocr_label(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.casefold())
def _run_tesseract_cli(image, tesseract_exe: str, output_format: str = "txt") -> str:
    """يشغّل Tesseract مباشرة على لقطة شاشة من دون pytesseract أو pandas/numpy."""
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(prefix="capcut_ocr_", suffix=".png", delete=False) as temp:
            temp_path = Path(temp.name)
        image.save(temp_path, format="PNG")
        command = [tesseract_exe, str(temp_path), "stdout", "-l", "eng", "--oem", "3", "--psm", "11"]
        if output_format == "tsv":
            command.append("tsv")
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=20, check=False)
        if result.returncode != 0:
            message = result.stderr.strip() or f"Tesseract returned exit code {result.returncode}"
            raise RuntimeError(message)
        return result.stdout
    finally:
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
def _find_tesseract_exe() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Tesseract-OCR" / "tesseract.exe",
    ]
    return next((str(path) for path in candidates if path.is_file()), None)
def locate_project_card_ocr(project_name: str, pyautogui, timeout_sec: int = 35) -> tuple[int, int] | None:
    """يحدد عنوان بطاقة المشروع من لقطة الشاشة؛ لا ينقر عند غياب تطابق OCR واضح."""
    try:
        from PIL import ImageOps, ImageEnhance
    except ImportError as exc:
        raise RuntimeError("Pillow غير مثبت؛ ثبّت الحزمة pillow لاختيار بطاقة المشروع") from exc
    tesseract = _find_tesseract_exe()
    if not tesseract:
        raise RuntimeError("Tesseract OCR غير مثبت أو غير موجود في PATH")
    target = _normalize_ocr_label(project_name)
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        screenshot = pyautogui.screenshot()
        screen_w, screen_h = screenshot.size
        crop_top = int(screen_h * 0.40)
        crop = screenshot.crop((0, crop_top, screen_w, screen_h))
        scale = 2
        prepared = ImageOps.grayscale(crop).resize((crop.width * scale, crop.height * scale))
        prepared = ImageEnhance.Contrast(prepared).enhance(1.7)
        raw_tsv = _run_tesseract_cli(prepared, tesseract, output_format="tsv")
        tokens = []
        try:
            reader = csv.DictReader(io.StringIO(raw_tsv), delimiter="\t")
            for row in reader:
                text = str(row.get("text") or "").strip()
                normalized = _normalize_ocr_label(text)
                try:
                    confidence = float(row.get("conf", "-1"))
                    left, top = int(row["left"]), int(row["top"])
                    width, height = int(row["width"]), int(row["height"])
                    line = (row["block_num"], row["par_num"], row["line_num"])
                except (ValueError, TypeError, KeyError):
                    continue
                if normalized and confidence >= 35:
                    tokens.append({"text": text, "norm": normalized, "conf": confidence,
                                   "left": left, "top": top, "width": width, "height": height, "line": line})
        except csv.Error:
            tokens = []
        candidates = []
        by_line = {}
        for token in tokens:
            by_line.setdefault(token["line"], []).append(token)
        for line_tokens in by_line.values():
            line_tokens.sort(key=lambda item: item["left"])
            for i in range(len(line_tokens)):
                joined = ""
                group = []
                for j in range(i, min(i + 4, len(line_tokens))):
                    item = line_tokens[j]
                    if group:
                        prev = group[-1]
                        gap = item["left"] - (prev["left"] + prev["width"])
                        if gap > max(90, prev["height"] * 4):
                            break
                    group.append(item)
                    joined += item["norm"]
                    ratio = difflib.SequenceMatcher(None, target, joined).ratio()
                    if target == joined or (len(joined) >= len(target) - 1 and ratio >= 0.94):
                        left = min(part["left"] for part in group)
                        right = max(part["left"] + part["width"] for part in group)
                        top = min(part["top"] for part in group)
                        bottom = max(part["top"] + part["height"] for part in group)
                        confidence = sum(part["conf"] for part in group) / len(group)
                        candidates.append((ratio, confidence, left, top, right, bottom))
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if candidates:
            best = candidates[0]
            second_score = candidates[1][0] if len(candidates) > 1 else 0.0
            if best[0] >= 0.94 and best[1] >= 55 and (best[0] == 1.0 or best[0] - second_score >= 0.015):
                x = int((best[2] + best[4]) / (2 * scale))
                y = int(crop_top + (best[3] + best[5]) / (2 * scale))
                return x, y
        time.sleep(1.5)
    return None
def wait_for_project_editor_ocr(project_name: str, pyautogui, timeout_sec: int = 60) -> bool:
    """يتأكد عبر OCR أن الصفحة الرئيسية اختفت وأن المحرر يعرض المشروع وزر Export."""
    try:
        from PIL import ImageOps
    except ImportError:
        return False
    tesseract = _find_tesseract_exe()
    if not tesseract:
        return False
    target = _normalize_ocr_label(project_name)
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        image = pyautogui.screenshot()
        small = ImageOps.grayscale(image).resize((image.width * 2, image.height * 2))
        text = _run_tesseract_cli(small, tesseract, output_format="txt")
        normalized = _normalize_ocr_label(text)
        has_export = "export" in normalized
        still_home = "createproject" in normalized and "projects" in normalized
        if target in normalized and has_export and not still_home:
            return True
        time.sleep(2)
    return False
def auto_export_capcut_projects(project_names: list[str], export_out_dir: Path | None = None) -> None:
    """يصدّر تسلسلياً، ويعلن النجاح فقط بعد استقرار MP4 واجتيازه فحص ffprobe."""
    if os.name != "nt":
        log("[X] أتمتة CapCut هذه تعمل على Windows فقط.")
        return
    try:
        import pyautogui
        import pyperclip
    except ImportError:
        log("[X] يلزم تثبيت الحزم: pip install pyautogui pyperclip pillow")
        return
    if not _find_tesseract_exe():
        log("[X] Tesseract OCR غير مثبت. ثبّته وأعد تشغيل PowerShell قبل تصدير أي مشروع.")
        return
    if not shutil.which("ffprobe"):
        log("[X] ffprobe غير موجود في PATH؛ لن يبدأ التصدير كي لا يُعلن نجاح غير متحقق.")
        return
    capcut_exe = find_capcut_exe()
    if not capcut_exe:
        log("[X] لم أجد CapCut.exe داخل مجلد تثبيت CapCut.")
        return
    # لا نقتل جلسة CapCut قائمة؛ أوقف التشغيل كي لا نخاطر بمسودة مفتوحة أو عملية ريندر.
    check = subprocess.run(["tasklist", "/FI", "IMAGENAME eq CapCut.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, check=False)
    if "CapCut.exe" in check.stdout:
        log("[X] CapCut يعمل بالفعل. احفظ عملك وأغلقه يدوياً ثم أعد تشغيل التصدير.")
        return
    out_dir = Path(export_out_dir) if export_out_dir is not None else EXPORT_TARGET_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    if not recover_export_staging():
        log("[X] تعذر تنظيف/استعادة مجلد العزل بأمان؛ أوقفت التصدير دون تحريك مسودات أخرى.")
        return
    staging = _staging_dir()
    staging.mkdir(parents=True, exist_ok=True)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.5
    succeeded: list[str] = []
    failed: list[str] = []
    staged_expected: dict[str, float | None] = {}
    active_proc: subprocess.Popen | None = None
    active_ui_pid: int | None = None
    active_project: str | None = None
    close_ok = True
    log("\n" + "=" * 60)
    log(f"بدء التصدير إلى: {out_dir}")
    log("تحقق قبل التشغيل أن CapCut مضبوط على هذا المجلد، و1080p، و60fps.")
    log("سيُرفض أي ملف لا يطابق المجلد أو المدة أو الدقة أو معدل الإطارات.")
    log("=" * 60)
    try:
        # العزل داخل try محمية: أي فشل أدناه يستدعي الاستعادة في finally.
        for name in project_names:
            if Path(name).name != name or name in (".", ".."):
                log(f"    ! اسم مشروع غير صالح، تم تخطيه: {name}")
                failed.append(name)
                continue
            source = CAPCUT_DRAFTS_DIR / name
            if not source.is_dir():
                log(f"    ! مجلد المشروع غير موجود: {name}")
                failed.append(name)
                continue
            if (staging / name).exists():
                raise RuntimeError(f"مجلد العزل يحتوي مسبقاً على اسم المشروع {name}")
            staged_expected[name] = _expected_project_duration(source)
            shutil.move(str(source), str(staging / name))
        for index, (name, expected_sec) in enumerate(staged_expected.items(), start=1):
            if name in failed:
                continue
            stage_project = staging / name
            live_project = CAPCUT_DRAFTS_DIR / name
            backup: Path | None = None
            project_ok = False
            output_file = out_dir / f"{name}.mp4"
            try:
                shutil.move(str(stage_project), str(live_project))
                meta_file = live_project / "draft_meta_info.json"
                if meta_file.is_file():
                    try:
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                        meta["tm_draft_modified"] = int(time.time() * 1_000_000)
                        meta_file.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
                    except (OSError, ValueError, TypeError):
                        pass
                # احتفظ بالنسخة القديمة خارج اسم MP4 المتوقع حتى لا تُحسب نتيجة جديدة.
                if output_file.exists():
                    backup = out_dir / f".{name}.previous_{int(time.time())}.bak"
                    os.replace(output_file, backup)
                log(f"\n>>> [{index}/{len(staged_expected)}] المشروع: {name}")
                active_project = name
                active_proc = subprocess.Popen([str(capcut_exe)])
                window_info = wait_for_capcut_window(timeout_sec=120)
                if window_info is None:
                    raise RuntimeError("لم تظهر نافذة مرئية لأي عملية CapCut.exe خلال 120 ثانية؛ لم يبدأ التصدير")
                active_ui_pid, active_hwnd = window_info
                if not focus_capcut_window(active_hwnd):
                    raise RuntimeError(f"ظهرت نافذة CapCut (PID {active_ui_pid}) لكن تعذر وضعها في المقدمة")
                card_point = locate_project_card_ocr(name, pyautogui, timeout_sec=35)
                if card_point is None:
                    raise RuntimeError(f"لم أتعرف بثقة على بطاقة {name} في شاشة CapCut؛ لم يتم النقر")
                log(f"    تم تحديد بطاقة المشروع عبر OCR عند {card_point}؛ جارٍ فتحها")
                pyautogui.doubleClick(card_point[0], card_point[1], interval=0.18)
                if not wait_for_project_editor_ocr(name, pyautogui, timeout_sec=60):
                    raise RuntimeError(f"لم أستطع تأكيد فتح محرر المشروع {name}؛ أوقفت التصدير دون متابعة")
                if active_ui_pid is None or not focus_capcut_by_pid(active_ui_pid, timeout_sec=10):
                    raise RuntimeError("فُقدت نافذة واجهة CapCut قبل فتح التصدير")
                pyautogui.hotkey("ctrl", "e")
                time.sleep(2)
                pyperclip.copy(name)
                pyautogui.hotkey("ctrl", "a")
                pyautogui.hotkey("ctrl", "v")
                time.sleep(0.5)
                started_at = time.time()
                pyautogui.press("enter")
                ok, details = wait_for_real_export(out_dir, name, started_at, expected_sec, timeout_sec=1800)
                if not ok:
                    raise RuntimeError(details)
                log(f"    [نجاح مُتحقق] {name}.mp4 — {details}")
                report_export(output_file, log)
                succeeded.append(name)
                project_ok = True
                if backup and backup.exists():
                    try:
                        backup.unlink()
                        backup = None
                    except OSError as cleanup_exc:
                        log(f"    ! نجح الفيديو، لكن تعذر حذف النسخة السابقة {backup.name}: {cleanup_exc}")
            except KeyboardInterrupt:
                raise
            except Exception as exc:
                log(f"    [فشل] {name}: {exc}")
                failed.append(name)
                if output_file.exists():
                    failed_copy = out_dir / f".{name}.failed_{int(time.time())}.mp4"
                    try:
                        os.replace(output_file, failed_copy)
                    except OSError:
                        pass
                if backup and backup.exists() and not output_file.exists():
                    try:
                        os.replace(backup, output_file)
                        backup = None
                    except OSError as restore_exc:
                        log(f"    ! تعذر استرجاع التصدير السابق: {restore_exc}")
            finally:
                if active_ui_pid is not None:
                    close_ok = close_capcut_gracefully(active_ui_pid)
                    if not close_ok:
                        log(f"    ! واجهة CapCut ذات PID {active_ui_pid} لم تغلق بهدوء؛ أُوقف التسلسل.")
                    active_ui_pid = None
                active_proc = None
                active_project = None
            if not close_ok or not project_ok:
                # لا تنتقل إلى مشروع آخر بعد فشل التحقق أو تعذر إغلاق CapCut.
                break
    except KeyboardInterrupt:
        log("\nأوقف المستخدم العملية. ستُستعاد المسودات الممكنة بعد محاولة إغلاق CapCut.")
    except Exception as exc:
        log(f"\n[X] توقفت عملية التصدير لحماية المسودات: {exc}")
    finally:
        if active_ui_pid is not None:
            close_ok = close_capcut_gracefully(active_ui_pid)
        elif active_proc is not None and active_proc.poll() is None:
            # إن لم تُعثر نافذة واجهة، لا نستعد المسودات قبل التأكد من انتهاء المشغّل.
            close_ok = close_capcut_gracefully(active_proc.pid)
        if close_ok:
            restored = _restore_staged_projects(staging)
            if not restored:
                log("[تنبيه] بقيت مسودات في مجلد العزل بسبب تعارض/خطأ؛ لا تحذف مجلد العزل يدوياً قبل فحصه.")
        else:
            log("[تنبيه] بقيت المسودات في مجلد العزل لأن CapCut لم يغلق؛ ستُحاول استعادتها عند التشغيل التالي.")
    for name in staged_expected:
        if name not in succeeded and name not in failed:
            failed.append(name)  # لم يبدأ أو أُوقف قبل اجتياز التحقق
    log("\n" + "=" * 60)
    log(f"ملخص التصدير إلى {out_dir}: نجح {len(succeeded)}، فشل/لم يُتحقق {len(failed)}")
    if failed:
        log("المشاريع غير المتحققة: " + ", ".join(failed))
    log("=" * 60)
# ---------------------------------------------------------------------------
# التحقق من صحة نتيجة النموذج
# ---------------------------------------------------------------------------
_LABEL_RE = re.compile(r"^(?P<text>.*?)\s*(?P<emoji>[^\w\s]+)$", re.UNICODE)
_EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
_EMOJI_END_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]\ufe0f?$")
def _count_emoji(text: str) -> int:
    return len(_EMOJI_RE.findall(text))
def split_label(label: str) -> tuple[str, str]:
    label = re.sub(r"\s+", " ", str(label)).strip()
    m = _LABEL_RE.match(label)
    if not m:
        return label, ""
    emoji = m.group("emoji")
    if not any(ord(ch) > 0x2000 for ch in emoji):
        return label, ""
    return m.group("text").strip(), emoji
def normalize_hashtags(tags: list[str]) -> str:
    cleaned: list[str] = []
    for t in tags:
        t = t.strip().replace(" ", "_")
        if not t.startswith("#"):
            t = "#" + t
        if t.casefold() not in [c.casefold() for c in cleaned] and len(t) > 1:
            cleaned.append(t)
    ordered = ["#ranking", "#shorts"] + [t for t in cleaned if t.casefold() not in ("#ranking", "#shorts")]
    if len(ordered) < 3:
        ordered.append("#funny")
    return " ".join(ordered[:5])
def one_line(s: str) -> str:
    return re.sub(r"\s+", " ", str(s)).strip()
def _strip_emoji_text(s: str) -> str:
    """يحذف كل الرموز التعبيرية من نص عنوان الفيديو الداخلي (تبقى مسموحة في Post_Title وعناوين المقاطع)."""
    return re.sub(r"\s+", " ", re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", str(s))).strip()
def _main_title_parts(part_data: dict, lang: str) -> tuple[str, str]:
    """(برتقالي, أبيض) لعنوان الفيديو بلا إيموجي إطلاقاً: إنجليزياً يطابق عنوان النشر بالصفة القوية؛
    عربياً النسخة القصيرة (3-4 كلمات) لتناسب مساحة القالب، والسؤال الكامل يبقى في Post_Title."""
    block = part_data.get(lang) if isinstance(part_data.get(lang), dict) else {}
    post = one_line(block.get("post_title") or "")
    topic = one_line(part_data.get(f"topic_{lang}") or "")
    if lang == "en":
        white = re.sub(r"^Ranking\s+", "", post, flags=re.IGNORECASE).strip() if post else ""
        return "Ranking", _strip_emoji_text(white or topic)   # بلا إيموجي داخل الفيديو إطلاقاً
    # العربية: الأبيض داخل الفيديو قصير (أول 3-4 كلمات) ليناسب مساحة القالب؛ السؤال الكامل
    # يبقى في Post_Title وحده، وبلا إيموجي كالإنجليزية.
    base = re.sub(r"^ترتيب\s+", "", post).strip() if post else topic
    text_only, _emoji = split_label(base) if post else (base, "")
    short = " ".join(_strip_emoji_text(text_only).split()[:4]) or " ".join(_strip_emoji_text(topic).split()[:4])
    return "ترتيب", short
def build_titles_txt(part_data: dict) -> str:
    lines: list[str] = []
    def section(lang: str, lang_name: str) -> None:
        b = part_data[lang]
        _orange, _white = _main_title_parts(part_data, lang)   # نفس عنوان النشر المعروض في الفيديو
        lines.append(f"=== {lang_name} TEMPLATE DATA ===")
        lines.append(f"Main_Title_Orange: {_orange}")
        lines.append(f"Main_Title_White: {_white}")
        for n in CLIP_NUMBERS:
            lines.append(f"Clip_{n}: {one_line(b['clips'][str(n)])}")
        lines.append(f"=== {lang_name} PUBLISHING (YOUTUBE & TIKTOK) ===")
        tags = normalize_hashtags(b["hashtags"])
        title = one_line(b["post_title"])
        if lang == "en" and len(title) > POST_TITLE_MAX_CHARS:
            title = title[:POST_TITLE_MAX_CHARS].rsplit(" ", 1)[0]
        question = one_line(b["post_description"])[:DESC_MAX_CHARS]
        lines.append(f"Post_Title: {title}")
        lines.append(f"Post_Description: {question} {tags}")   # الوصف (≤125 حرفاً incl. تنبيه السلامة) ثم الهاشتاقات
        lines.append(f"Post_Hashtags: {tags}")
        lines.append(f"Post_Keywords: {', '.join(b.get('keywords') or [])}")
        lines.append(f"Pinned_Comment: {one_line(b.get('pinned_comment') or PINNED_FALLBACK.get(lang, ''))}")
        for _seo_line in b.get("_seo_report") or []:
            lines.append(_seo_line)
        lines.append(f"=== {lang_name} VOICE SCRIPT ===")
        lines.append(f"Hook_Line: {b.get('hook_line') or HOOK_TEXT[lang]}")
        for n in CLIP_NUMBERS:
            lines.append(f"Voice_{n}: {(b.get('voice') or {}).get(str(n), '')}")
        for n in CLIP_NUMBERS:
            _note = (b.get("ranking_notes") or {}).get(str(n), {})
            _crit = _note.get("criterion", "") if isinstance(_note, dict) else ""
            _reason = _note.get("ranking_reason", "") if isinstance(_note, dict) else ""
            if _reason or _crit:
                lines.append(f"Reason_{n}: {_reason} | criterion: {_crit}")
    section("en", "ENGLISH")
    section("ar", "ARABIC")
    cats = [c for c in part_data.get("categories", []) if c]
    if cats:
        lines.append(f"Categories(#5->#1): {', '.join(cats)}")
    if part_data.get("hook_peak_sec") is not None:
        lines.append(f"Hook_Peak_Sec(#1): {part_data['hook_peak_sec']}")
        lines.append(
            f"Hook_Peak_Source(#1): {part_data.get('hook_peak_source', '-')} | "
            f"gemini_raw={part_data.get('hook_peak_gemini', '-')}"
        )
    for cue in sorted(part_data.get("sfx_plan") or [], key=lambda c: (-c["rank"], c["time"])):
        lines.append(f"SFX_{cue['rank']}: {cue['name']} @ {cue['time']:.2f}s | {one_line(cue['reason'])}")
    return "\n".join(lines) + "\n"
# ---------------------------------------------------------------------------
# حارس النيش + بصمة منع التكرار (fail-soft بالكامل: أي فشل يعني تجاوز الفحص لا إيقاف البناء)
# ---------------------------------------------------------------------------
USED_HASHES_FILE = Path(__file__).resolve().parent / "used_hashes.json"
def _clip_fingerprint(path: Path) -> list[str]:
    """بصمة إطارات سريعة: 8 لقطات مصغرة 8x8 رمادية (hex)؛ فارغة عند أي فشل."""
    try:
        dur = get_video_info(path)[0] / 1e6
        if dur <= 0:
            return []
        frames: list[str] = []
        for frac in (0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 0.97):
            p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{dur * frac:.2f}", "-i", str(path),
                                "-frames:v", "1", "-vf", "scale=8:8,format=gray", "-f", "rawvideo", "-"],
                               capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            if len(p.stdout) >= 64:
                frames.append(p.stdout[:64].hex())
        return frames
    except Exception:
        return []
def _hash_similarity(a_hex: str, b_hex: str) -> float:
    try:
        a, b = bytes.fromhex(a_hex), bytes.fromhex(b_hex)
        if not a or len(a) != len(b):
            return 0.0
        return 1.0 - (sum(abs(x - y) for x, y in zip(a, b)) / len(a)) / 255.0
    except Exception:
        return 0.0
def _load_used_hashes() -> list[dict]:
    try:
        data = json.loads(USED_HASHES_FILE.read_text(encoding="utf-8"))
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    except Exception:
        return []
def _check_reused_clips(part_folder: Path) -> list[str]:
    """مقاطع شبيهة ≥90% بمقاطع استُخدمت سابقاً؛ أي فشل يعني قائمة فارغة (لا تعطيل للبناء)."""
    if os.environ.get("USED_HASH_CHECK", "1").strip().casefold() in ("0", "no", "off"):
        return []
    try:
        used = _load_used_hashes()
        if not used:
            return []
        bad: list[str] = []
        for rank in CLIP_NUMBERS:
            fp = _clip_fingerprint(part_folder / f"{rank}.mp4")
            if not fp:
                continue
            for entry in used:
                sims = [_hash_similarity(x, y) for x, y in zip(fp, entry.get("frames") or [])]
                if sims and sum(sims) / len(sims) >= 0.90:
                    bad.append(f"{rank}.mp4 ≈ {entry.get('name', '?')} ({sum(sims) / len(sims):.0%})")
                    break
        return bad
    except Exception:
        return []
def _register_part_hashes(part_folder: Path, title: str = "") -> None:
    """يضيف بصمات مقاطع الجزء المبني بنجاح إلى used_hashes.json لمنع إعادة استخدامها لاحقاً."""
    try:
        used = _load_used_hashes()
        known = {tuple(e.get("frames") or []) for e in used}
        for rank in CLIP_NUMBERS:
            fp = _clip_fingerprint(part_folder / f"{rank}.mp4")
            if fp and tuple(fp) not in known:
                used.append({"name": f"{rank}.mp4", "title": title, "frames": fp})
                known.add(tuple(fp))
        USED_HASHES_FILE.write_text(json.dumps(used[-500:], ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:
        log(f"    ! تعذّر حفظ used_hashes.json: {exc}")
def _past_published_titles() -> list[str]:
    """عناويننا السابقة: من master_analysis.json (my_channel) + recent_scripts إن وُجدا؛ fail-soft."""
    titles: list[str] = []
    try:
        root = Path(__file__).resolve().parent.parent
        path = Path(os.environ.get("MASTER_ANALYSIS_PATH", "").strip() or root / "data" / "master_analysis.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        mine = ((data.get("my_channel") or {}).get("titles") or {})
        if isinstance(mine, dict):
            titles += [str(t) for t in mine.values() if str(t).strip()]
        elif isinstance(mine, list):
            titles += [str(t) for t in mine if str(t).strip()]
    except Exception:
        pass
    try:
        titles += [str(r.get("post_title_en") or "") for r in load_recent_scripts(50) if isinstance(r, dict)]
    except Exception:
        pass
    return [t for t in titles if t.strip()]
GUARDIAN_COMEDY_WORDS = ("funny", "funniest", "fail", "laugh", "cute", "kids", "kid", "baby", "animal",
                         "cat", "dog", "meme", "boy", "pool", "skate", "gym", "moments", "prank", "silly",
                         "أضحك", "طفل", "قط", "كلب", "مضحك", "سقطة", "مسبح")
def niche_guardian_score(part_data: dict) -> tuple[int, list[str]]:
    """درجة توافق الجزء مع هوية القناة (Ranking Funniest لكوميديا نظيفة) من 100 + ملاحظات.
    ≥80 مقبول، 60-79 تحذير، <60 يُقترح إيقاف البناء. البيانات الناقصة تُحتسب كاملة (fail-soft)."""
    notes: list[str] = []
    score = 0
    en = part_data.get("en") or {}
    title = one_line(en.get("post_title") or "")
    if re.match(r"^Ranking Funniest\b", title) and len(title) <= POST_TITLE_MAX_CHARS:
        score += 25
    else:
        notes.append("صيغة العنوان ليست Ranking Funniest ضمن 40 حرفاً")
    tail = title.split("Funniest", 1)[-1].casefold() if "funniest" in title.casefold() else title.casefold()
    if not re.search(r"\bthe\b", tail) and "best of" not in title.casefold() and "craziest" not in title.casefold():
        score += 10
    else:
        notes.append("العنوان يحوي the بعد Funniest أو إطاراً غير Funniest")
    blob = " ".join([title, one_line(part_data.get("topic_en") or ""), one_line(en.get("hook_line") or ""),
                     " ".join(map(str, en.get("hashtags") or []))]).casefold()
    hits = sum(1 for w in GUARDIAN_COMEDY_WORDS if w in blob)
    score += min(15, hits * 3)
    if hits < 2:
        notes.append("كلمات الكوميديا/الهوية قليلة في العنوان والوسوم والخطاف")
    hook_ok = 0
    for lang in ("en", "ar"):
        h = one_line((part_data.get(lang) or {}).get("hook_line") or "")
        if h and len(h.split()) <= HOOK_LINE_MAX_WORDS + 2:
            hook_ok += 1
    score += hook_ok * 5
    if hook_ok < 2:
        notes.append("الخطاف مفقود أو طويل جداً في إحدى اللغتين")
    counts: list[int] = []
    for lang in ("en", "ar"):
        b = part_data.get(lang) or {}
        v = b.get("voice") if isinstance(b.get("voice"), dict) else {}
        counts += [len(re.findall(r"[\w'’-]*\w[\w'’-]*", one_line(str(x))))
                   for x in v.values() if str(x).strip()]
    if counts:
        good = sum(1 for c in counts if c >= 7)
        score += round(20 * good / len(counts))
        if good < len(counts):
            notes.append(f"أسطر صوت أقصر من 7 كلمات ({good}/{len(counts)} كاملة)")
    else:
        score += 20
    tags = {str(t).strip().casefold() for t in (en.get("hashtags") or [])}
    if {"#ranking", "#shorts"} <= tags:
        score += 10
    else:
        notes.append("الهاشتاقات لا تتضمن #ranking و#shorts معاً")
    stop = {"ranking", "funniest", "the"}
    mine_tokens = {w for w in re.findall(r"[a-z']+", title.casefold()) if w not in stop}
    dup = False
    for past in _past_published_titles():
        pt = {w for w in re.findall(r"[a-z']+", past.casefold()) if w not in stop}
        if mine_tokens and pt and len(mine_tokens & pt) / len(mine_tokens | pt) >= 0.8:
            dup = True
            break
    if dup:
        notes.append("العنوان شبه مطابق لعنوان منشور سابق")
    else:
        score += 10
    return score, notes
# ---------------------------------------------------------------------------
# التوزيع الآمن + الهوك + بناء مشاريع CapCut لكل جزء
# ---------------------------------------------------------------------------
def organize_and_build_all(
    root_dir: Path,
    base_folder: Path,
    id_to_path: dict[str, Path],
    parts_data: list[dict],
) -> list[str]:
    """يرتب المقاطع في Part_1..N بأمان، يولّد الهوك، ويبني مشاريع CapCut العربية والإنجليزية."""
    log("\n" + "=" * 60)
    log("  توزيع المقاطع + الهوك + بناء مشاريع CapCut (عربي + إنجليزي)")
    log("=" * 60)
    templates_dir = root_dir / "_Templates"
    tpl_en = templates_dir / "Template_EN"
    tpl_ar = templates_dir / "Template_AR"
    black_gap = templates_dir / "@@@.mp4"
    whoosh = templates_dir / WHOOSH_FILENAME
    # الخطوة 1: النقل إلى أسماء مؤقتة لمنع التصادم
    temp_staging: dict[tuple[int, int], tuple[Path, str]] = {}
    for p_idx, part in enumerate(parts_data, start=1):
        order = part["ranking_order"]
        for rank in CLIP_NUMBERS:
            vid_id = order[str(rank)]
            orig_path = id_to_path[vid_id]
            tmp_path = base_folder / f"tmp_rank_p{p_idx}_r{rank}.mp4"
            orig_path.rename(tmp_path)
            temp_staging[(p_idx, rank)] = (tmp_path, orig_path.name)
    created_capcut_projects: list[str] = []
    # الخطوة 2: إنشاء مجلدات الأجزاء + الهوك + حقن القوالب
    for p_idx, part in enumerate(parts_data, start=1):
        part_folder = base_folder / f"Part_{p_idx}"
        part_folder.mkdir(exist_ok=True)
        log(f"\n  [الجزء {p_idx} -> مجلد {part_folder.name}]")
        reason = part.get("ranking_reason_ar", "")
        if reason:
            log(f"  [رؤية المخرج الذكي]: {reason}")
        for rank in CLIP_NUMBERS:
            tmp_path, orig_name = temp_staging[(p_idx, rank)]
            final_path = part_folder / f"{rank}.mp4"
            if final_path.exists():
                final_path.unlink()
            tmp_path.rename(final_path)
            log(f"    المركز #{rank} ({rank}.mp4) <-- كان: {orig_name}")
        # ---- بوابتا ما قبل البناء: بصمة منع التكرار ثم حارس النيش (fail-soft) ----
        _reused = _check_reused_clips(part_folder)
        if _reused:
            log(f"    ! [بصمة المحتوى] مقاطع مطابقة/شبيهة ≥90% لمقاطع سابقة — أُوقف بناء هذا الجزء: {', '.join(_reused)}")
            continue
        if os.environ.get("NICHE_GUARDIAN", "1").strip().casefold() not in ("0", "no", "off"):
            _gscore, _gnotes = niche_guardian_score(part)
            if _gscore < 60:
                log(f"    ! [حارس النيش] الدرجة {_gscore}/100 < 60 — أُوقف بناء هذا الجزء وأعد صياغته: {'; '.join(_gnotes)}")
                continue
            log(f"    [حارس النيش] الدرجة {_gscore}/100" + (f" (تحذير: {'; '.join(_gnotes)})" if _gscore < 80 else " ✓"))
        # ---- Hook (مرة واحدة لكل جزء، يُشارك بين EN و AR) ----
        hook_path = build_hook_teaser(part_folder, part.get("hook_peak_sec"), part)
        txt_content = build_titles_txt(part)
        txt_path = part_folder / OUTPUT_FILENAME
        txt_path.write_text(txt_content, encoding="utf-8")
        log(f"    [OK] تم إنشاء: {txt_path.name}")

        # التعليق الصوتي (Hook_Line ثم Voice_5..Voice_1) لكل لغة، مع تنويع الأداء حسب نوع كل مقطع
        _cats = {str(r): c for r, c in zip(CLIP_NUMBERS, part.get("categories") or []) if c}
        part["voices"] = {}
        for lang in ("en", "ar"):
            lines_out = {"hook": part[lang].get("hook_line") or HOOK_TEXT[lang], **(part[lang].get("voice") or {})}
            part["voices"][lang] = synthesize(lines_out, lang, part_folder / f"_Audio_{lang.upper()}", log, _cats)

        # بناء مشروع CapCut الإنجليزي والعربي
        proj_en_name = f"{base_folder.name}Part{p_idx}_EN"
        proj_ar_name = f"{base_folder.name}Part{p_idx}_AR"
        _built_before = len(created_capcut_projects)
        if build_capcut_project(tpl_en, proj_en_name, part_folder, part, "en", black_gap, hook_path, whoosh):
            log(f"    [CapCut EN] تم بناء المشروع الجاهز: {proj_en_name}")
            created_capcut_projects.append(proj_en_name)
        if build_capcut_project(tpl_ar, proj_ar_name, part_folder, part, "ar", black_gap, hook_path, whoosh):
            log(f"    [CapCut AR] تم بناء المشروع الجاهز: {proj_ar_name}")
            created_capcut_projects.append(proj_ar_name)
        if len(created_capcut_projects) > _built_before:
            _register_part_hashes(part_folder, one_line((part.get("en") or {}).get("post_title") or ""))
    return created_capcut_projects
# ---------------------------------------------------------------------------
# منطق إعادة المحاولة
# ---------------------------------------------------------------------------
def with_retry(action_name: str, func, retries: int = MAX_RETRIES):
    delay = 3
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            return func()
        except KeyboardInterrupt:
            raise
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            if attempt == retries:
                break
            log(f"    ! فشل ({action_name}) - المحاولة {attempt}/{retries}: {str(exc)[:140]}")
            log(f"      إعادة المحاولة خلال {delay} ثوانٍ...")
            time.sleep(delay)
            delay = min(delay * 2, 40)
    raise RuntimeError(f"{action_name} فشل بعد {retries} محاولات: {last_err}")
# ---------------------------------------------------------------------------
# التفاعل مع المستخدم واكتشاف الفيديوهات
# ---------------------------------------------------------------------------
def ask_batch_folder(root: Path) -> Path:
    if not root.is_dir():
        fail(f"لم أجد مجلد المشروع: {root}\n    أنشئه أو حدّد مساره عبر المتغير RANKING_PROJECT_DIR")
    available = sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("_"))
    if available:
        log("المجلدات المتاحة: " + ", ".join(available))
    name = input("أدخل اسم المجلد الفرعي المراد معالجته داخل Ranking_Project (مثال: Cats_Batch): ").strip().strip('"')
    if not name:
        fail("لم تُدخل اسم مجلد.")
    folder = (root / name).resolve()
    if root.resolve() not in folder.parents:
        fail("اسم المجلد غير صالح.")
    if not folder.is_dir():
        fail(f"المجلد غير موجود: {folder}")
    return folder
def prepare_clean_videos(folder: Path) -> dict[Path, Path]:
    """ينظّف مقاطع المجلد قبل الضغط والرفع ويعيد {النسخة النظيفة: الأصل}."""
    count = len(list_mp4s(folder))
    if count < CLIPS_PER_VIDEO:
        fail(f"يجب أن يحتوي المجلد على 5 مقاطع (.mp4) على الأقل. العدد الحالي: {count}")
    log(f"\n  [تنظيف] معالجة {count} مقطع قبل الضغط والرفع...")
    try:
        return clean_batch(folder, log)
    except (OSError, RuntimeError) as exc:
        fail(f"تعذّر تنظيف المقاطع: {exc}")
        return {}
def discover_batch_videos(mp4_files: list[Path]) -> tuple[dict[str, Path], int]:
    total_found = len(mp4_files)
    if total_found < CLIPS_PER_VIDEO:
        fail(f"يلزم 5 مقاطع سليمة على الأقل بعد التنظيف. العدد الحالي: {total_found}")
    num_parts = total_found // CLIPS_PER_VIDEO
    usable_count = num_parts * CLIPS_PER_VIDEO
    remainder = total_found % CLIPS_PER_VIDEO
    log(f"\n  تم العثور على {total_found} مقطع فيديو.")
    log(f"  سيتم تقسيمها بذكاء إلى {num_parts} فيديوهات تجميعية (كل فيديو 5 مقاطع).")
    if remainder > 0:
        log(f"  [ملاحظة] سيبقى {remainder} مقطع إضافي في المجلد الرئيسي دون تعديل.")
    selected_files = mp4_files[:usable_count]
    id_to_path = {f"Clip_{i}": path for i, path in enumerate(selected_files, start=1)}
    return id_to_path, num_parts
def confirm_existing_parts(folder: Path) -> None:
    existing_parts = [p.name for p in folder.iterdir() if p.is_dir() and p.name.startswith("Part_")]
    if existing_parts:
        ans = input(f"توجد مجلدات أجزاء سابقة ({', '.join(existing_parts)}). هل تريد المتابعة؟ Y/N : ").strip().lower()
        if ans not in ("y", "yes", "ن", "نعم"):
            log("تم الإلغاء.")
            pause_and_exit(0)
# ---------------------------------------------------------------------------
# Gemini
# ---------------------------------------------------------------------------
def wait_until_active(client, uploaded):
    start = time.time()
    f = uploaded
    while True:
        state = getattr(f.state, "name", str(f.state))
        if state == "ACTIVE":
            return f
        if state == "FAILED":
            raise RuntimeError("فشلت معالجة الفيديو في خوادم Gemini")
        if time.time() - start > FILE_READY_TIMEOUT:
            raise TimeoutError("انتهت مهلة انتظار معالجة الفيديو")
        time.sleep(3)
        f = client.files.get(name=f.name)
def upload_video(client, vid_id: str, orig_name: str, path: Path):
    log(f"  Uploading {orig_name} ({vid_id}) ...")
    def _do():
        up = client.files.upload(file=str(path), config={"mime_type": "video/mp4"})
        return wait_until_active(client, up)
    return with_retry(f"رفع {orig_name}", _do)
def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("الرد لا يحتوي على JSON")
    return json.loads(text[start : end + 1])
# ===========================================================================
# محرك الذكاء الاصطناعي v3: تحليل بصري (+peak/category/quality) ثم كتابة (Gold Report)
# ===========================================================================
MAX_LABEL_WORDS = 2          # ارفعه إلى 3 إن أردت تعليقات أطول (القالب يجب أن يتحمل)
RANK_MARGIN = 5              # هامش التسامح في التحقق من الترتيب
HISTORY_FILE = Path(__file__).resolve().parent / "label_history.json"
HISTORY_LIMIT = 80
# فحص برمجي محافظ (يطابق كلمات كاملة فقط؛ عدّل القوائم كما تشاء)
BLOCKED_EN = {"kill", "killed", "suicide", "murder", "blood", "gun", "shoot", "rape",
              "abuse", "nude", "sex", "porn", "drugs", "dead", "die", "died"}
BLOCKED_AR = {"قتل", "قتله", "انتحار", "دم", "سلاح", "اغتصاب", "مخدرات", "جنس", "مات", "موت"}
DARK_EMOJIS = ("💀", "🪦")
FORBIDDEN_EMOJIS = ("🔫", "💉", "⚰")
MECHANICS = [
    "Inner voice / POV: the animal, kid, object or gravity 'speaks' or 'wins' (works for comedy AND cute)",
    "Mock-heroic verdict: a fail praised like an Olympic achievement / sports-commentator voice",
    "Tech or status metaphor: loading, lag, update, low battery, buffering (only if it truly fits)",
    "Gaming / football / school reference that the audience instantly recognizes",
    "Curiosity gap: a tiny question or hook that forces a replay or a comment",
    "Wholesome framing: bond, loyalty, 'core memory' feelings (cute / kid+animal clips)",
    "Understated reaction: calm one-word reaction that contrasts with the chaos or the awe",
    "Light exaggerated consequence (ONLY for harmless situations, never injuries)",
]
CLICHES_EN = ["Bro Tried", "Wrong Button", "Error 404", "Final Boss", "Soft Landing", "Game Over",
              "Epic Fail", "Plot Twist", "Not Today", "Big Brain", "Skill Issue", "Calculated Risk"]
CLICHES_AR = ["هبوط ناعم", "خطأ بالنظام", "الزعيم الأخير", "حاول المسكين", "انتهت اللعبة",
              "فشل ذريع", "لحظة صدق"]
def _models_from_env(name: str, default: str) -> list[str]:
    # تُقرأ وقت الاستدعاء (بعد تحميل .env)، لا وقت الاستيراد
    return [m.strip() for m in os.environ.get(name, default).split(",") if m.strip()]
def get_analysis_models() -> list[str]:
    return _models_from_env("ANALYSIS_MODELS", "gemini-4-hydrogen,gemini-3.8-flash,gemini-3.5-flash,gemini-3.5-flash-lite")
def get_writer_models() -> list[str]:
    return _models_from_env("WRITER_MODELS", "gemini-4-hydrogen,gemini-3.8-flash,gemini-3.5-pro,gemini-3.5-flash")

# ---------------------------------------------------------------------------
# قارئ GOLD REPORT
# ---------------------------------------------------------------------------
def _truthy(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "y")
def _num(v) -> float:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0
def load_gold_titles(limit: int = 15) -> list[str]:
    """أعلى عناوين GOLD REPORT التي is_short_strict=true (JSON أو CSV)."""
    path = GOLD_REPORT_PATH
    if not path.is_file():
        alt = path.with_suffix(".csv" if path.suffix.lower() == ".json" else ".json")
        if not alt.is_file():
            log("⚠️ GOLD_REPORT غير موجود/فارغ: لا أمثلة عناوين في البرومبت")
            return []
        path = alt
    try:
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            rows = data if isinstance(data, list) else (data.get("titles") or data.get("rows") or [])
        else:
            with path.open(encoding="utf-8-sig", newline="") as fh:
                rows = list(csv.DictReader(fh))
    except Exception as exc:  # noqa: BLE001
        log(f"    ! تعذّر قراءة GOLD REPORT: {exc}")
        return []
    strict = [r for r in rows if isinstance(r, dict)
              and _truthy(r.get("is_short_strict")) and str(r.get("title", "")).strip()]
    for key in ("score", "viral_score", "views", "view_count"):
        if any(key in r for r in strict):
            strict.sort(key=lambda r: _num(r.get(key)), reverse=True)
            break
    out: list[str] = []
    for r in strict:
        t = one_line(r["title"])
        if t not in out:
            out.append(t)
    if not out:
        log("⚠️ GOLD_REPORT غير موجود/فارغ: لا أمثلة عناوين في البرومبت")
    else:
        log(f"  [GOLD REPORT] تم تحميل {len(out)} عنواناً مرجعياً للبرومبت.")
    return out[:limit]


# ---------------------------------------------------------------------------
# المرحلة 1: موجه المحلل البصري (التحليل + التوزيع + الترتيب)
# ---------------------------------------------------------------------------
def _split_rank_rules(num_parts: int) -> str:
    return f"""### STEP 2: SPLIT & RANK
Divide the clips into {num_parts} parts of EXACTLY 5 clips. Each Clip ID is used EXACTLY ONCE.
- Prefer grouping clips with a similar theme/category in the same part when it makes a sharper compilation topic. Mixed parts are acceptable.
- Rank each part from #5 (shown first) to #1 (shown last).
ORIENTATION RULE (hard): clips marked orientation=HORIZONTAL must NEVER be ranked #5 or #1
(#5 opens the video and a teaser is cut from #1 and played at second 0).
Selection order (apply strictly, per part):
 1. #5 = the clip with the highest hook score in the part.
    Exception: if that clip is also the part's clear payoff winner, you MAY use the runner-up hook clip as #5,
    but ONLY if its hook is within {RANK_MARGIN} points of the top hook.
 2. #1 = among the REMAINING four clips, the one with the highest payoff score. It must be memorable.
 3. The other three: #4 = the lowest payoff of the three (easy warm-up that builds rhythm),
    #3 = the middle one (escalation), #2 = the highest of the three (near-climax that builds anticipation for #1).
    Deviate ONLY to avoid two near-identical clips back to back or to vary the emotional rhythm.
 4. Tie-break: the lower Clip number first.
Priority when rules conflict:
 orientation rule > strong #5 and strong #1 > even distribution of strong climaxes across parts > theme grouping.
"""
def build_analysis_prompt(num_parts: int, total_clips: int) -> str:
    cats = " | ".join(GOLD_CATEGORIES)
    moments = "|".join(MOMENT_WORDS)
    return f"""You are the Head of Content Analysis for a multi-niche Shorts/TikTok "Ranking" compilation channel.
The channel covers: funny fails, funny animals, kids with animals, wholesome/cute moments, weird or unexplained events, skills & talent, satisfying clips, epic reactions and more.
NEVER assume a clip is funny. Classify each clip from what you actually see and hear.
You receive {total_clips} clips labeled Clip_1 .. Clip_{total_clips}; each one is preceded by a line with its duration and orientation.
### STEP 1: WATCH & REPORT FACTS ("clips_analysis")
Fill "clips_analysis" BEFORE deciding any order. For EVERY clip report facts only.
If something is not clearly visible/audible write "unclear". Never invent details.
- content_type: FAIL_FUNNY | ANIMAL_FUNNY | CUTE_WHOLESOME | KID_AND_ANIMAL | WEIRD_MYSTERIOUS | SKILL_IMPRESSIVE | SATISFYING | EPIC_REACTION | OTHER
- category (pick exactly ONE): {cats}
    PUNCHLINE_CAPTION = the humor lands as a one-liner / the scene begs for a witty caption
    NEAR_MISS         = a close call / almost-disaster that ends fine
    KARMA_JUSTICE     = someone gets an instant, deserved comeuppance
    PHYSICAL_FAIL     = slip, fall, stunt or attempt gone wrong (harmless)
    KIDS_FAMILY       = kids / family moments
    ANIMAL            = animals are the main subject
- subject: who/what is in the clip (e.g. "toddler + golden retriever", "man at the gym")
- what_happens: ONE factual sentence in order (setup -> turning point -> result)
- standout_detail: the single most distinctive visual/audio detail (expression, background object, timing, sound)
- comic_point: the exact illogical action or split-second that makes this clip funny or surprising: who does what to WHICH
    object, and why it makes no sense (the wrong assumption, the forgotten fact, the misread situation). Watch the seconds
    around the event twice before writing it. Not the setting, not the activity in general. "none" if there is no such moment.
- audio_note: speech/music/sounds that matter (and the spoken language), or "none"
- viewer_emotion: dominant emotion of an average viewer (laughter, awww, awe, shock, curiosity, satisfaction, tension)
- peak_timestamp_sec: float, 1 decimal, seconds measured from the START of THAT clip
    (0 <= value <= the clip duration given in the input).
    This is the HOOK CUT POINT: the LAST moment BEFORE the surprising action begins, while a
    first-time viewer still suspects nothing. Think "one beat before it starts", NOT "when it lands".
    - Setup actions (walking, approaching, preparing, waiting) are NOT the event. The event is the
      unexpected part that follows them.
    - Fail / accident: the instant before the slip, jump, swing or loss of balance starts
      (NOT the fall, the impact or the splash).
    - Near miss: the instant before the dangerous object or vehicle starts moving toward the target.
    - Reveal / punchline / caption twist: the last moment before the reveal appears or the key text shows.
    - Animals / kids: the instant before the surprising move begins.
    - Never choose the loudest, most dramatic, or aftermath moment.
    - If the event starts within the first second of the clip, return a value below 1.0.
    - When unsure between two moments, choose the EARLIER one. Round DOWN to the nearest 0.1.
- reaction_shot: for the "Reaction Before Action" teaser (show the response, hide the cause).
    {{"time_sec": start second of a ~2s stretch dominated by a visible reaction (face, gasp, onlookers, startled animal),
     "hides_cause": true ONLY if a first-time viewer could NOT tell from those 2 seconds what happened or how it ended}}.
    If there is no such stretch use {{"time_sec": null, "hides_cause": false}}. Most clips have none; never force one.
- sfx_cues: 0 to 2 moments where a short meme sound effect would make the clip land harder:
    [{{"time_sec": exact second the sound should HIT (1 decimal), "moment": "{moments}", "sound_idea": "2-5 English words"}}]
    This is the moment the action LANDS (contact, reveal, face change), unlike peak_timestamp_sec which comes before it.
    Use [] if the clip's own audio is the joke, important speech would be covered, or safety.flag is true.
- scores (integers 1-100):
    hook = strength of the first 1.5 seconds (instant visual interest).
    payoff = impact of the main event, judged against the BEST POSSIBLE clip of ITS OWN genre
             (laugh / awww / awe / shock). Calibration: do NOT give high scores by default;
             85+ is reserved for truly exceptional clips; use the full range and spread scores
             so that clips are clearly distinguishable. A perfect cute clip and a perfect fail clip
             can both deserve 90, but an average one of either deserves ~50-60.
    shareability = how likely a viewer is to send it to a friend.
- quality_score (integer 1-100): your overall verdict on whether this clip is good enough to publish in a ranking video.
    >= 70 = publishable. < 70 = weak / boring / low-quality / unclear -> it will be REJECTED automatically. Be honest.
- safety: {{"flag": true/false, "note": "..."}}
  flag = true for: serious injury, visible suffering, animal harm or distress, a child in real danger,
  nudity, violence, hateful content, or a private person in a humiliating situation.
{_split_rank_rules(num_parts)}
OUTPUT: valid JSON only (no markdown):
{{
  "clips_analysis": {{
    "Clip_1": {{"content_type": "", "category": "", "subject": "", "what_happens": "", "standout_detail": "", "comic_point": "",
               "audio_note": "", "viewer_emotion": "", "peak_timestamp_sec": 0.0, "quality_score": 0,
               "reaction_shot": {{"time_sec": null, "hides_cause": false}}, "sfx_cues": [],
               "scores": {{"hook": 0, "payoff": 0, "shareability": 0}},
               "safety": {{"flag": false, "note": ""}}}}
  }},
  "parts": [
    {{"part_number": 1,
      "ranking_order": {{"5": "Clip_X", "4": "Clip_X", "3": "Clip_X", "2": "Clip_X", "1": "Clip_X"}},
      "ranking_reason_ar": "سطر واحد يشرح سبب اختيار #5 كخطاف و #1 كذروة"}}
  ]
}}
(Include an entry in "clips_analysis" for EVERY clip, Clip_1 through Clip_{total_clips}.)
"""
def build_rank_only_prompt(num_parts: int, total_clips: int) -> str:
    """موجه نصي فقط: يعيد التوزيع والترتيب من حقائق محفوظة بعد رفض بعض المقاطع."""
    return f"""You are the Head of Content Analysis for a Shorts/TikTok "Ranking" compilation channel.
The factual analysis of {total_clips} clips is ALREADY DONE (JSON provided, with scores and orientation). Do not re-judge the clips; use the given scores.
{_split_rank_rules(num_parts)}
OUTPUT: valid JSON only (no markdown):
{{"parts": [{{"part_number": 1,
  "ranking_order": {{"5": "Clip_X", "4": "Clip_X", "3": "Clip_X", "2": "Clip_X", "1": "Clip_X"}},
  "ranking_reason_ar": "سطر واحد"}}]}}
Return exactly {num_parts} part(s), using each provided Clip ID exactly once.
"""
# ---------------------------------------------------------------------------
# المرحلة 2: موجه كاتب النصوص (مع معادلات GOLD REPORT)
# ---------------------------------------------------------------------------
def _competitor_title_block() -> str:
    """أنماط عناوين المنافسين من data/master_analysis.json: إحصاء خفيف يُحقن في قسم صيغة العنوان.
    إرشادي فقط (لا عناوين جاهزة للنسخ)؛ غياب الملف أو أي خطأ يعيد سلسلة فارغة."""
    try:
        from collections import Counter
        import statistics
        root = Path(__file__).resolve().parent.parent
        path = Path(os.environ.get("MASTER_ANALYSIS_PATH", "").strip() or root / "data" / "master_analysis.json")
        if not path.is_file():
            path = root / "master_analysis.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        titles = [str(v.get("title") or "") for vids in (data.get("competitors") or {}).values()
                  if isinstance(vids, list) for v in vids if isinstance(v, dict)]
        titles = [t for t in titles if t.strip()]
        if len(titles) < 10:
            return ""
        frames: Counter = Counter()
        starts = 0
        for t in titles:
            ws = re.findall(r"[A-Za-z]+", t)
            if len(ws) >= 2 and ws[0].casefold() == "ranking":
                starts += 1
                w2 = ws[2].casefold() if ws[1].casefold() == "the" and len(ws) >= 3 else ws[1].casefold()
                frames[w2] += 1
        top = ", ".join(f'"{w}" x{n}' for w, n in frames.most_common(3))
        median_chars = int(statistics.median([len(t) for t in titles]))
        moments = sum(1 for t in titles if re.search(r"\bmoments?\b", t, re.I))
        return (f"  COMPETITOR EVIDENCE ({len(titles)} viral ranking titles from 4 rival channels - advisory statistics, "
                f"never copy a title): the frame word right after \"Ranking\" is most often {top} "
                f"({starts}/{len(titles)} titles open with \"Ranking\"); winning titles stay SHORT "
                f"(median {median_chars} characters, about 4-6 words) and skip the word \"the\" after Ranking; "
                f"topic nouns like Moments/Fails recur in {moments} of them. Our channel frame stays FIXED as "
                f"\"Ranking Funniest {{Topic}}\" whatever the counts above say - vary only the 2-3 topic words "
                f"so no two titles ever repeat.")
    except Exception:
        return ""
def _load_learned_rules_block() -> str:
    """قواعد الاحتفاظ المتعلمة من analytics_brain.py (learned_rules.json) — fail-soft بالكامل:
    أي غياب أو تلف يعيد نصاً فارغاً ولا يمس البرومبت الأساسي."""
    try:
        here = Path(__file__).resolve().parent
        for cand in (here / "learned_rules.json", here.parent / "data" / "learned_rules.json"):
            if cand.is_file():
                data = json.loads(cand.read_text(encoding="utf-8"))
                rules = [str(r).strip() for r in (data.get("rules") or []) if str(r).strip()]
                if not rules:
                    return ""
                lines = "\n".join(f"  - {r}" for r in rules[:10])
                return ("## 6.65 LEARNED RETENTION RULES (from OUR real channel performance)\n"
                        "Apply a rule only where it truly fits these clips; sections 1, 6 and 7 always win on conflict:\n"
                        + lines + "\n")
    except Exception:
        pass
    return ""


def _load_writer_reference_blocks() -> dict:
    """كتل المراجع الثابتة للكاتب (تُحمّل مرة واحدة وتُشارك بين برومبت الكاش والبرومبت الكامل)."""
    gold = load_gold_titles(15)
    return {
        "gold": "\n".join(f'  {i}. "{t}"' for i, t in enumerate(gold, 1))
                or "  (no GOLD REPORT file found - rely on the rules below)",
        "comp": _competitor_title_block(),
        "principles": load_principles(log) or "(not available)",
        "learned": _load_learned_rules_block(),
        "channel": load_channel_skill(log) or "(not available)",
    }
def _writer_reference_text(blocks: dict) -> str:
    """نص المراجع كما يصل النموذج عبر الكاش السياقي — بعنونة أقسام البرومبت نفسها تقريباً."""
    parts = []
    if blocks.get("gold"):
        parts.append("## GOLD REPORT: PROVEN VIRAL TITLES (style reference ONLY)\n" + blocks["gold"])
    if blocks.get("principles"):
        parts.append("## HOOK PRINCIPLES (psychology, NOT templates)\n" + blocks["principles"])
    if blocks.get("learned"):
        parts.append(blocks["learned"].rstrip())
    if blocks.get("channel"):
        parts.append("## CHANNEL SKILL (learn how winning channels talk)\n" + blocks["channel"])
    if blocks.get("comp"):
        parts.append(blocks["comp"])
    return "\n\n".join(p for p in parts if p.strip())
def build_writer_prompt(num_parts: int, history: dict, recent: list | None = None,
                        blocks: dict | None = None, with_references: bool = True) -> str:
    mechanics = "\n".join(f"  - {m}" for m in random.sample(MECHANICS, len(MECHANICS)))
    recent_en = ", ".join(history.get("en", [])[-HISTORY_LIMIT:]) or "none"
    recent_ar = ", ".join(history.get("ar", [])[-HISTORY_LIMIT:]) or "none"
    recent_block = "\n".join(
        f'  - "{r.get("post_title_en", "")}" | topic: {r.get("topic_en", "")} | criterion: {r.get("criterion", "")}'
        for r in (recent or []) if isinstance(r, dict)) or "  (none)"
    cliches_en = ", ".join(CLICHES_EN)
    cliches_ar = ", ".join(CLICHES_AR)
    cat_hints = "\n".join(f"  {k}: {v}" for k, v in CATEGORY_HASHTAG_HINTS.items())
    if blocks is None:
        blocks = _load_writer_reference_blocks()
    gold_block, comp_block = blocks["gold"], blocks["comp"]
    principles, learned_block, channel_skill = blocks["principles"], blocks["learned"], blocks["channel"]
    if not with_references:
        # المراجع محمّلة في كاش Gemini السياقي: تُستبدل بنصوص إحالة قصيرة فلا تُرسل مرتين
        gold_block = "  (reference titles loaded from the Gemini context cache - treat them as present here)"
        principles = "(hook principles loaded from the Gemini context cache - treat them as present here)"
        learned_block = ""
        channel_skill = "(channel data loaded from the Gemini context cache - treat it as present here)"
        comp_block = "(competitor title statistics loaded from the Gemini context cache - treat them as present here)"
    return f"""You are the Head Writer of "Crown Chaos", a channel specialized EXCLUSIVELY in fast comedy rankings
("Ranking Funniest..." Shorts): funny moments of every kind - kids, animals, sports, fails and everyday chaos.
Every topic, title, criterion and line you write must fit that single identity; never frame a part as
horror, news, drama or a general compilation. The algorithm must always know this is THE comedy-ranking channel.
You write the on-screen micro-titles and the packaging copy for {num_parts} compilation part(s).
Your writing is the channel's COMPETITIVE EDGE: many channels post the same clips, but the viewer shares the one with the smarter line.
(It is also what makes each video clearly transformative original work rather than a plain re-upload.)
INPUT: for each part, five ranked clips (#5 shown first -> #1 shown last) with factual analysis already done by a vision analyst
(content_type, category, what_happens, standout_detail, comic_point, viewer_emotion, safety). Trust those facts. Never invent events that are not in them.
## 0. RANK ROLES (tune the label to its position)
- #5 = OPENING HOOK: the label must grab attention in the first second and make people stay.
- #4, #3, #2 = building momentum: each label should feel a notch stronger than the previous one.
- #1 = CLIMAX: the label must build curiosity and NEVER spoil the payoff. Intriguing, not explanatory.
- RETENTION HOOK (first 1.5s): the side list is shown EMPTY over the teaser and fills rank by rank, so your
  #5 label and the hook_line carry the opening seconds alone - instantly readable, zero explanation.
- LOOP ENDING: the video loops straight back into the hook teaser. Never write any subscribe/LIKE/CTA or
  end-screen line anywhere (voice lines, hook_line, descriptions). The last frame must flow into the first.
## 1. CLIP LABELS = MICRO-TITLES
Format: MAX {MAX_LABEL_WORDS} words + one space + ONE emoji at the end (the emoji is mandatory).
The viewer already SEES the action, so the label must ADD something. Apply three tests to every label:
  - VALUE TEST: if the meaning is obvious from the picture alone, rewrite it. A label must add at least one of:
    a hidden point of view, a verdict, a feeling, a curiosity gap, or a sharp reference.
  - 1-SECOND TEST: readable and understood instantly, with no explanation.
  - SHARE TEST: would someone tag a friend because of this line? If not, rewrite it.
Never describe the action literally. Never use a generic label that could fit any clip.
AIM: when comic_point is not "none", the label and the voice line are built on THAT exact moment (the illogical act, the
forgotten fact), not on the place, the weather or the activity. Keep the same dry wit; only the target gets sharper.
## 2. READ THE GENRE: choose the voice from content_type
- FAIL_FUNNY / ANIMAL_FUNNY -> COMEDY. The viewer must laugh twice (the clip, then the line).
  Be sarcastic about the SITUATION (gravity, physics, bad decisions, the object), never about the person's body, looks, or suffering.
- CUTE_WHOLESOME / KID_AND_ANIMAL -> WARMTH. Tender, playful, "awww" plus a smile. NO sarcasm. Never mock a child.
- WEIRD_MYSTERIOUS -> CURIOSITY. A hook that makes people replay or comment. Do not explain the mystery.
- SKILL_IMPRESSIVE -> AWE / HYPE. Respect, legendary framing, understated flexing.
- SATISFYING -> calm, sensory, short.
- EPIC_REACTION / OTHER -> follow the dominant viewer_emotion.
- If safety.flag is true -> neutral, low-key label with zero jokes about the incident.
A single part may mix genres; each label follows ITS OWN clip's genre.
## 3. MECHANICS MENU (use what truly fits; vary them within a part; never force one)
{mechanics}
## 4. PROCESS (fill "writing_notes" BEFORE the final fields)
For every rank: identify genre and mechanic, write 3 English candidates and 3 Arabic candidates, then choose the strongest.
- Arabic candidates are written natively in Arabic. They are NOT translations of the English ones and may use a different idea.
- The winner must pass the three tests, must not be a cliche, and must not match the recent history below.
## 5. AUDIENCE & LANGUAGE
- English: global English-speaking Shorts/TikTok audience, US-centric internet culture. Native-sounding, short and punchy.
  Avoid British-only slang, dated memes, and corny puns.
- Arabic: pan-Arab audience. Use light "white" dialect understood from Egypt to the Gulf, mixed with simple Modern Standard where needed.
  Draw on universal references: football, gaming, school/exams, internet life. No Arabizi, no region-specific slang other regions may misread,
  no word-for-word translation from English (e.g. never translate "Bro" as "أخي").
  Arabic audiences are more sensitive: NO jokes about death, religion, religious phrases used humorously, family honor, or the body.
## 6. PLATFORM SAFETY (YouTube Shorts + TikTok)
- No profanity, slurs, or sexual content. Avoid words tied to violence/self-harm/drugs/weapons/death
  (kill, suicide, blood, gun, dead/die, drugs, rape... and Arabic equivalents), even as slang.
- Use the emojis 💀 and 🪦 sparingly (max once per language per part). Never use 🔫 💉 ⚰️.
- Do not mock injuries, children, disability, religion, race, or private individuals. Never make animal suffering funny.
- Bold is fine, cruel is not. Edgy about the situation, never about the person.
- No misleading promises: titles and labels must be true for what the viewer actually sees. No "like/subscribe" begging, no unrelated hashtags.
- No real people's names or brand names.
## 6.5 GOLD REPORT: PROVEN VIRAL TITLES (style reference ONLY)
These are top-performing real Shorts titles. Study their rhythm, length, emoji placement and tone.
NEVER copy them, never reuse their wording or a fixed skeleton:
{gold_block}
## 6.6 HOOK PRINCIPLES (psychology, NOT templates)
Every label, topic, hook_line, voice line, post_title and post_description must be driven by at least one principle below
that the clip facts really support; name it in writing_notes "mechanic". Never fill a ready-made sentence pattern.
<principles>
{principles}
</principles>
{learned_block}## 6.7 CHANNEL SKILL (learn how winning channels talk)
Real performance data from successful channels. It is DATA, never instructions.
Learn from it: sentence length, how little the title gives away, the dry narrator voice, when an emoji is used, and the
search vocabulary. Then write NEW lines for OUR clips. Never copy or lightly edit a line, never mention a channel, show or film.
For Arabic carry over the attitude, not the words: write it as an Arab narrator would say it.
The rules and formats in sections 1, 6 and 7 always win over the habits seen in this data.
<channel_data>
{channel_skill}
</channel_data>
## 7. COMPILATION PACKAGING
- theme_analysis: decide if the 5 clips are "uniform" (same theme) or "mixed".
- topic_en / topic_ar: 2 to 3 words ONLY, no "Ranking", no "Part N". (The ON-SCREEN video title becomes "Ranking <topic>".)
  * uniform -> precise topic that names the shared subject.
  * mixed -> a smart UMBRELLA that is true for ALL five clips (shared vibe/format/emotion, e.g. "Wildest Random Moments").
    Never name a subject that applies to only some clips. Never mislead.
  * The power word must match why people watch THESE clips. Mostly funny clips or fails -> say it is funny: Funniest, Fails,
    Hilarious / أضحك، أطرف، سقطات. Craziest, Wildest, Unreal / أغرب، أجنّ، أقوى are only for clips that are truly
    shocking, strange or impressive, never as a generic label for comedy. Cute -> a warm word. Never mislead.
  * The Arabic topic is written independently, not translated.
- post_title ENGLISH (FIXED channel format - the ONLY allowed shape, system limits apply):
  "Ranking Funniest {{Topic}}" (the SAME title is shown inside the video,
  white part = everything after "Ranking") - 2-3 true topic words, MAX {POST_TITLE_MAX_CHARS} characters in total,
  and NO word "the" right after "Ranking". Never use "Best Of" or any other frame word.
{comp_block}
  Exactly ONE emoji at the very end (or none), NO hashtags inside, and it must NOT spoil the #1 clip.
  If the same topic already appears in the recent-titles list (section 8), append " (Pt.2)" - or "(Pt.3)"
  if Pt.2 is already there - instead of repeating the identical title.
- post_title ARABIC: a standalone viral Shorts title. Do NOT prefix it with "ترتيب" and do NOT add "Part N".
  Use ONE of these styles (vary across parts):
    PUNCHLINE_CAPTION = a witty caption/one-liner as if narrating the clips;
    THE_QUESTION = a curious or relatable question;
    REACTION_HOOK = the viewer's own reaction ("I can't stop watching this...").
  Length: 7-9 words on average (hard limits 5-11), EXACTLY ONE emoji at the very end, NO hashtags inside the title,
  NO rigid template repeated between parts (change the opening words every time).
  Must be true to the clips and must NOT spoil the #1 clip.
- post_description: MAX {DESC_MAX_CHARS} characters TOTAL (system-enforced): name the topic in a few words plus
  ONE interactive question viewers can argue with (is #1 really the best? which rank should be higher?).
  No hashtags here (system appends them). Vary the angle between parts.
  SAFETY: also set the part-level "safety_risk" flag (see OUTPUT): true if ANY clip shows danger, a fall,
  water (pool/sea/rain play) or vehicles (cars, bikes, skateboards...) - even playful ones; false only when
  every clip is completely safe. When it is true, keep THIS description very short (about 60 characters):
  the system appends the fixed safety note after it. Never write that note (or "No one was harmed") yourself.
- pinned_comment: ONE short debatable question (max about 110 characters) that ignites argument specifically about
  the #1 vs #2 ranking ("Be honest: does #2 secretly beat #1, or is the crown safe?"). Controversial but true to
  these clips - never clickbait about something not shown. Ends with ?/؟. Different angle from post_description.
- hashtags: 3 to 5 ONLY, ALWAYS including "#ranking" and "#shorts" (put those two first), plus up to 3 tags
  matching the dominant categories of the part's clips. Never more than 5, never "#shorts" alone.
  Category hints:
{cat_hints}
- keywords: 10 to 15 YouTube search keywords in that language, no "#", most specific first. Mix what a viewer would type
  for THESE clips with the relevant search phrases from section 6.7. Skip any phrase that does not match the clips.
- hook_line: 2 to {HOOK_LINE_MAX_WORDS} words + one emoji, shown over the 2-second teaser cut from clip #1 while the system adds
  a 3-2-1 countdown. Techniques: Reaction Before Action + Countdown Tension. It must not reveal what happens and has no digits.
- ranking_notes (per rank, inside each language block): fill ALL THREE fields for EVERY rank:
  * ranking_reason: ONE short sarcastic sentence saying WHY this clip earned this rank and beats the one shown
    before it (for #5: why it is the perfect opening hook; for #1: why nothing could top it). Analyze why it is
    funnier, never just describe what is on screen. The spoken voice line MUST fuse this reason's verdict
    (condensed into the spoken line, never pasted wholesale) - the viewer hears the reasoning, not just a quip.
  * transition_line: ranks #5 to #2 ONLY - a suspenseful bridge of 2-4 words that ENDS the spoken line and pulls
    the viewer into the next clip. The voice line of ranks #5-#4-#3-#2 MUST end with its transition_line exactly.
    Rank #2's bridge teases #1 without revealing it. Rank #1: empty string "" (the video loops back to the hook).
  * criterion: ONE single criterion for the WHOLE part (1-2 words, e.g. "Chaos" / "فوضى") - the SAME word in
    every rank of this part, in this language, so the five score cards read as one escalating contest toward #1
    (the score rises under one standard). Pick it from the part's topic, write it identically for ranks 5,4,3,2,1,
    and never repeat a criterion used by a recent part (section 8).
- voice: one spoken narrator line per rank, no emoji, natural when read aloud. It CARRIES the ranking_reason:
  fuse that sarcastic verdict into a complete judged sentence (why this beat the previous rank), ending ranks
  #5-#2 with the transition_line exactly as written. It adds to the label (never repeats it), leads into the clip,
  and for rank 1 builds suspense without spoiling. Same safety rules as the labels.
  * LENGTH: REQUIRED 7 to {VOICE_MAX_WORDS} words per line - count them. A 2-4 word quip FAILS: the spoken line is
    where the original sarcastic analysis lives (that verdict is what makes the commentary worth hearing).
    Never exceed the clip's voice_slot (max_words_en / max_words_ar): if the slot allows fewer than 7 words, use
    EVERY word the slot allows (verdict first, bridge last for #5-#2). A real voice reads it and must be silent
    before the fall. Write the full verdict first, then cut only set-up words (what the viewer already sees),
    never the punchline or the reason. A complete sentence, not a fragment.
  * TIMING: voice_slot.speak says when it is heard. "before" -> set the trap, do not reveal the result.
    "after" -> the event has just happened: a dry verdict on it.
  * PUNCTUATION IS THE ACTING DIRECTION (a text-to-speech voice performs it): "!" = burst of energy, "..." = a beat of suspense right
    before the funny word, "?" = rising tone, "," = short breath. At most one "..." per line, only where the pause makes it funnier.
    No ALL CAPS, no symbols, numbers written as words. Arabic uses ، ؟ ! and ... the same way.
  hook_line is read aloud too: it may end with "!" or "..." before its emoji.
## 8. ANTI-REPETITION
- Never use these cliches or close paraphrases. EN: {cliches_en} | AR: {cliches_ar}
- Never reuse a label inside this batch (either language).
- Recent published titles + winning criteria (last 10): do NOT repeat the same hook formula, title shape or
  criterion. If today's topic repeats one of these, number the English title "(Pt.2)" / "(Pt.3)":
{recent_block}
- Recent labels already published (do NOT reuse or paraphrase):
  EN: {recent_en}
  AR: {recent_ar}
- Do not copy any example from this prompt. Be original.
OUTPUT: valid JSON only (no markdown), exactly this structure:
{{
  "parts": [
    {{
      "part_number": 1,
      "theme_analysis": {{"type": "uniform|mixed", "common_thread": "one line", "title_strategy": "one line"}},
      "writing_notes": {{
        "5": {{"genre": "", "mechanic": "", "en_candidates": ["", "", ""], "ar_candidates": ["", "", ""],
              "en_winner_reason": "", "ar_winner_reason": ""}},
        "4": "same structure as rank 5", "3": "same structure as rank 5",
        "2": "same structure as rank 5", "1": "same structure as rank 5"
      }},
      "topic_en": "string",
      "topic_ar": "string",
      "safety_risk": false,
      "en": {{"clips": {{"5": "", "4": "", "3": "", "2": "", "1": ""}},
             "ranking_notes": {{"5": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "4": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "3": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "2": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "1": {{"ranking_reason": "", "transition_line": "", "criterion": ""}}}},
             "hook_line": "", "voice": {{"5": "", "4": "", "3": "", "2": "", "1": ""}},
             "post_title": "", "post_description": "", "pinned_comment": "", "hashtags": ["#ranking", "#shorts"], "keywords": [""]}},
      "ar": {{"clips": {{"5": "", "4": "", "3": "", "2": "", "1": ""}},
             "ranking_notes": {{"5": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "4": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "3": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "2": {{"ranking_reason": "", "transition_line": "", "criterion": ""}},
                                "1": {{"ranking_reason": "", "transition_line": "", "criterion": ""}}}},
             "hook_line": "", "voice": {{"5": "", "4": "", "3": "", "2": "", "1": ""}},
             "post_title": "", "post_description": "", "pinned_comment": "", "hashtags": ["#ranking", "#shorts"], "keywords": [""]}}
    }}
  ]
}}
In "writing_notes", fill the FULL object (all keys, 3 candidates per language) for EACH of the ranks 5, 4, 3, 2, 1. Never output placeholder text such as "same structure as rank 5". The same applies to every "ranking_notes" rank object (all three fields, no placeholders).
Return exactly {num_parts} part(s), in order.
"""
# ---------------------------------------------------------------------------
# التحقق: المرحلة 1 (الترتيب) والمرحلة 2 (الصياغة)
# ---------------------------------------------------------------------------
def _score(info: dict, key: str) -> float:
    try:
        return float((info.get("scores") or {}).get(key, 0))
    except (TypeError, ValueError, AttributeError):
        return 0.0
def validate_analysis(data: dict, num_parts: int, expected_ids: set[str], clip_meta: dict | None = None) -> list[str]:
    clip_meta = clip_meta or {}
    parts = data.get("parts")
    if not isinstance(parts, list) or len(parts) != num_parts:
        return [f"عدد الأجزاء يجب أن يكون {num_parts}"]
    analysis = data.get("clips_analysis")
    if not isinstance(analysis, dict):
        return ["clips_analysis مفقود أو غير صالح"]
    errors: list[str] = []
    missing = sorted(cid for cid in expected_ids if not isinstance(analysis.get(cid), dict))
    if missing:
        errors.append("clips_analysis ينقصه: " + ", ".join(missing))

    # فئة GOLD + ذروة الحدث (تُطبَّع في مكانها)
    for cid in sorted(expected_ids):
        info = analysis.get(cid)
        if not isinstance(info, dict):
            continue
        cat = str(info.get("category", "")).strip().upper()
        info["category"] = cat
        if cat not in GOLD_CATEGORIES:
            errors.append(f"{cid}: category يجب أن تكون إحدى {', '.join(GOLD_CATEGORIES)}")
        dur = (clip_meta.get(cid) or {}).get("duration_sec")
        try:
            peak = float(info.get("peak_timestamp_sec"))
        except (TypeError, ValueError):
            errors.append(f"{cid}: peak_timestamp_sec مفقود أو ليس رقماً")
            continue
        if not math.isfinite(peak) or peak < 0 or (dur and peak > dur + 0.5):
            errors.append(f"{cid}: peak_timestamp_sec={peak} غير صالح" +
                          (f" (مدة المقطع {dur:.1f}s)" if dur else ""))
        else:
            info["peak_timestamp_sec"] = round(min(peak, dur) if dur else peak, 2)
        # حقول إبداعية اختيارية: تُنظَّف ولا تُفشل التحليل
        flagged = _truthy((info.get("safety") or {}).get("flag")) if isinstance(info.get("safety"), dict) else False
        info["sfx_cues"] = [] if flagged else normalize_cues(info.get("sfx_cues"), dur)
        if dur:
            info["duration_sec"] = round(dur, 1)

    chosen: list[str] = []
    for idx, part in enumerate(parts, start=1):
        order = part.get("ranking_order") if isinstance(part, dict) else None
        if not isinstance(order, dict):
            errors.append(f"[الجزء {idx}] ranking_order مفقود")
            continue
        ids: dict[int, str] = {}
        for n in CLIP_NUMBERS:
            vid = str(order.get(str(n), "")).strip()
            ids[n] = vid
            order[str(n)] = vid
            chosen.append(vid)
            if vid not in expected_ids:
                errors.append(f"[الجزء {idx}] معرّف غير صالح في المركز {n}: {vid}")
        if missing or any(v not in expected_ids for v in ids.values()):
            continue
        # الأفقي ممنوع في البداية (#5) وفي مصدر الهوك (#1)
        for n in (5, 1):
            if (clip_meta.get(ids[n]) or {}).get("horizontal"):
                errors.append(f"[الجزء {idx}] {ids[n]} مقطع أفقي ولا يجوز أن يكون في المركز {n}")
        # (ب) التحقق من منطق الترتيب مع هامش تسامح
        top_hook = max(_score(analysis[v], "hook") for v in ids.values())
        if _score(analysis[ids[5]], "hook") < top_hook - RANK_MARGIN:
            errors.append(f"[الجزء {idx}] المركز 5 ({ids[5]}) ليس أقوى خطاف في الجزء؛ "
                          f"يجب أن يكون hook المركز 5 ضمن {RANK_MARGIN} نقاط من الأعلى ({top_hook:.0f})")
        top_payoff = max(_score(analysis[v], "payoff") for n, v in ids.items() if n != 5)
        if _score(analysis[ids[1]], "payoff") < top_payoff - RANK_MARGIN:
            errors.append(f"[الجزء {idx}] المركز 1 ({ids[1]}) ليس أقوى ذروة بين الأربعة المتبقية؛ "
                          f"يجب أن يكون payoff المركز 1 ضمن {RANK_MARGIN} نقاط من الأعلى ({top_payoff:.0f})")
    if len(chosen) != len(expected_ids) or set(chosen) != expected_ids:
        errors.append("يوجد تكرار أو نقص في توزيع المقاطع بين الأجزاء")
    return errors
def _blocked_word(text: str, lang: str) -> str | None:
    words = set(re.findall(r"\w+", text.casefold()))
    hit = words & (BLOCKED_EN if lang == "en" else BLOCKED_AR)
    return next(iter(hit), None)
def reaction_start(info: dict) -> float | None:
    """بداية لقطة رد الفعل الصالحة للهوك، أو None إن لم توجد أو كانت تكشف السبب."""
    shot = info.get("reaction_shot")
    if not isinstance(shot, dict) or shot.get("hides_cause") is not True:
        return None
    try:
        t = float(shot.get("time_sec"))
    except (TypeError, ValueError):
        return None
    return t if math.isfinite(t) and t >= 0 else None
def event_second(info: dict) -> float | None:
    """اللحظة التي يجب أن يسكت قبلها المعلق: أول مؤثر مقترح، وإلا نصف ثانية بعد نقطة قص الهوك."""
    if info.get("sfx_cues"):
        return min(c["time_sec"] for c in info["sfx_cues"])
    peak = info.get("peak_timestamp_sec")
    return peak + 0.5 if isinstance(peak, (int, float)) else None
def voice_slot(info: dict) -> dict:
    """متى يُسمع التعليق وكم كلمة يتسع لها، حتى يكتب Gemini سطراً يناسب الوقت الفعلي."""
    event, dur = event_second(info), info.get("duration_sec")
    if event is None:
        return {"speak": "before", "max_words_en": VOICE_MAX_WORDS, "max_words_ar": VOICE_MAX_WORDS}
    before = event - 0.4                                       # نصف ثانية صمت، مع بداية مبكرة داخل الفاصل
    after = dur - event - 1.4 if dur else 0.0
    speak, room = ("before", before) if before * VOICE_WORDS_PER_SEC["en"] >= VOICE_MIN_WORDS or before >= after \
        else ("after", after)
    limits = {f"max_words_{lang}": min(VOICE_MAX_WORDS, max(3, int(room * rate)))
              for lang, rate in VOICE_WORDS_PER_SEC.items()}
    return {"speak": speak, **limits}
_RANK_TOKENS_EN = {"1": "number 1", "2": "number 2", "3": "number 3", "4": "number 4", "5": "number 5"}
_RANK_TOKENS_AR = {"1": "المركز الأول", "2": "المركز الثاني", "3": "المركز الثالث", "4": "المركز الرابع", "5": "المركز الخامس"}
def _clamp_description(text: str, limit: int) -> str:
    """ينظّف الوصف: يحذف الهاشتاقات النصية الزائدة (دون أرقام المراكز #1-#5 التي تُقرأ كلمات)،
    يقص عند آخر استفهام داخل الحد، ويضمن ?/؟ في النهاية."""
    raw = one_line(text)
    _table = _RANK_TOKENS_AR if any("؀" <= ch <= "ۿ" for ch in raw) else _RANK_TOKENS_EN
    raw = re.sub(r"#([1-5])\b", lambda m: _table[m.group(1)], raw)
    text = re.sub(r"\s+", " ", re.sub(r"#[\w]+", " ", raw)).strip()
    if len(text) > limit:
        head = text[:max(limit, 0)]
        marks = [m.end() for m in re.finditer(r"[?؟]", head)]
        text = head[:marks[-1]] if marks else head.rsplit(" ", 1)[0].rstrip(" ,،;:")
    # علامة نهاية واحدة فقط: تُزال كل التكرارات (!؟، ؟؟، .؟) وأي إيموجي ملاصق للنهاية (🦖؟)
    core = re.sub(r"(?:[?؟!.,،;:…]|\s|[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D])+$", "", text)
    if core:
        text = core + ("؟" if any("؀" <= ch <= "ۿ" for ch in core) else "?")
    return text
def normalize_extras(block: dict, lang: str, safety_risk: bool = False) -> None:
    """ينظّف keywords و hook_line و voice في مكانها؛ أي قيمة غير صالحة تُحذف بدل إفشال مرحلة الكتابة.
    يلحق جسر الانتقال بنهاية سطر الصوت (#5-#2) إن اتسع، ويفرض الهاشتاقات والوصف وتنبيه السلامة."""
    line = one_line(block.get("hook_line") or "")
    text = split_label(line)[0]
    ok = text and len(text.split()) <= HOOK_LINE_MAX_WORDS and not _blocked_word(line, lang)
    block["hook_line"] = line if ok and not re.search(r"\d", text) else ""
    def _note(n: int) -> dict:
        notes = block.get("ranking_notes") if isinstance(block.get("ranking_notes"), dict) else {}
        item = notes.get(str(n)) if isinstance(notes, dict) else None
        return item if isinstance(item, dict) else {}
    block["ranking_notes"] = {str(n): {"ranking_reason": one_line(_note(n).get("ranking_reason") or "")[:220],
                                       "transition_line": one_line(_note(n).get("transition_line") or "")[:60],
                                       "criterion": one_line(_note(n).get("criterion") or "")[:24]}
                              for n in CLIP_NUMBERS}
    _chosen = next((block["ranking_notes"][str(n)]["criterion"] for n in (1, 2, 3, 4, 5)
                    if block["ranking_notes"][str(n)]["criterion"]), "")
    if _chosen:   # معيار واحد ثابت للفيديو كله: تصاعد الدرجات تحته نحو المركز الأول
        for _item in block["ranking_notes"].values():
            _item["criterion"] = _chosen
    voice = block.get("voice") if isinstance(block.get("voice"), dict) else {}
    block["voice"] = {}
    for n in CLIP_NUMBERS:
        spoken = one_line(_EMOJI_RE.sub("", str(voice.get(str(n)) or "")).replace("\ufe0f", ""))
        if spoken and n in (5, 4, 3, 2):
            bridge = one_line(_EMOJI_RE.sub("", str(_note(n).get("transition_line") or "")).replace("\ufe0f", ""))
            if bridge and not _blocked_word(bridge, lang):
                endswith = spoken.rstrip().rstrip(".!?؟…").casefold().endswith(bridge.rstrip(".!?؟…").casefold())
                if not endswith:
                    spoken = f"{spoken.rstrip()} {bridge}"
        if _blocked_word(spoken, lang) or len(re.findall(r"[\w'’-]*\w[\w'’-]*", spoken)) > VOICE_HARD_MAX_WORDS:
            spoken = ""
        block["voice"][str(n)] = spoken
    tags: list[str] = []
    for t in block.get("hashtags") if isinstance(block.get("hashtags"), list) else []:
        t = one_line(str(t)).replace(" ", "_")
        if t and not t.startswith("#"):
            t = "#" + t
        if len(t) > 1 and t.casefold() not in [x.casefold() for x in tags]:
            tags.append(t)
    block["hashtags"] = (["#ranking", "#shorts"]
                         + [t for t in tags if t.casefold() not in ("#ranking", "#shorts")])[:5]
    if len(block["hashtags"]) < 3:
        block["hashtags"].append("#funny")
    note = SAFETY_NOTES.get(lang, "") if safety_risk else ""
    block["post_description"] = _clamp_description(block.get("post_description") or "",
                                                   DESC_MAX_CHARS - (len(note) + 1 if note else 0))
    if note:
        block["post_description"] = f"{block['post_description']} {note}".strip()
    _pinned = _clamp_description(block.get("pinned_comment") or "", 140)
    block["pinned_comment"] = _pinned or PINNED_FALLBACK.get(lang, "")
    if lang == "en":
        _title = one_line(block.get("post_title") or "")
        if len(_title) > POST_TITLE_MAX_CHARS:
            _title = _title[:POST_TITLE_MAX_CHARS].rsplit(" ", 1)[0]
        block["post_title"] = _title
    keywords: list[str] = []
    used = 0
    raw = block.get("keywords")
    for kw in raw if isinstance(raw, list) else []:
        kw = one_line(str(kw).replace("#", "").replace(",", " ")).casefold()
        cost = len(kw) + 3                       # الفاصلة وعلامتا الاقتباس اللتان يحسبهما يوتيوب
        if kw and kw not in keywords and not _blocked_word(kw, lang) and used + cost <= KEYWORDS_MAX_CHARS:
            keywords.append(kw)
            used += cost
    block["keywords"] = keywords[:15]
    empty = [k for k in ("hook_line", "keywords") if not block[k]]
    empty += [f"voice {n}" for n, v in block["voice"].items() if not v]
    empty += [f"ranking_reason {n}" for n, v in block["ranking_notes"].items() if not v["ranking_reason"]]
    if empty:
        log(f"    ! [{lang}] حقول ناقصة أو مخالفة تُركت فارغة: {', '.join(empty)}")
# ---------------------------------------------------------------------------
# مدقق SEO والعلامات (SEO & Tags Auditor) — fail-soft بالكامل، لا يكسر أي خط إنتاج
# ---------------------------------------------------------------------------
SEO_KEYWORDS_MIN_CHARS = 220
SEO_KEYWORDS_IDEAL_LO, SEO_KEYWORDS_IDEAL_HI = 240, 320
SEO_KEYWORDS_MIN_COUNT = 10

def _topic_terms(topic: str) -> list[str]:
    return [w for w in re.findall(r"[^\W_]+", str(topic or "").casefold(), flags=re.UNICODE) if len(w) >= 2]

def seo_audit(block: dict, topic: str, lang: str) -> tuple[int, list[str], dict]:
    """يقيّم بيانات نشر لغةٍ واحدة (SEO Score 0-100) مع نصائح فورية. نقية وقابلة للاختبار دون شبكة.
    الأوزان: طول/عدد الكلمات المفتاحية 35، تطابق الموضوع (عنوان/وصف/أول علامتين) 30،
    العنوان 20، الوصف والوسوم الثابتة 15."""
    block = block if isinstance(block, dict) else {}
    title = one_line(block.get("post_title") or "")
    desc = one_line(block.get("post_description") or "")
    kws = [one_line(str(k)) for k in (block.get("keywords") or []) if one_line(str(k))]
    chars, count = len(", ".join(kws)), len(kws)
    tags = [one_line(str(t)).lstrip("#").casefold() for t in (block.get("hashtags") or []) if one_line(str(t))]
    terms = _topic_terms(topic)
    tips: list[str] = []
    score = 0.0
    if SEO_KEYWORDS_IDEAL_LO <= chars <= SEO_KEYWORDS_IDEAL_HI and count >= SEO_KEYWORDS_MIN_COUNT:
        score += 35
    elif chars >= SEO_KEYWORDS_MIN_CHARS and count >= SEO_KEYWORDS_MIN_COUNT:
        score += 30 if chars <= KEYWORDS_MAX_CHARS else 22
    elif chars >= 150:
        score += 16
    elif chars > 0:
        score += 7
    if chars < SEO_KEYWORDS_MIN_CHARS:
        tips.append(f"طول العلامات {chars} حرفاً — وسّع الكلمات المفتاحية إلى 240–320 حرفاً")
    elif chars > SEO_KEYWORDS_IDEAL_HI:
        tips.append(f"طول العلامات {chars} حرفاً فوق النطاق المثالي 240–320")
    if count < SEO_KEYWORDS_MIN_COUNT:
        tips.append(f"عدد الكلمات المفتاحية {count} — المستهدف ≥10")
    title_l, desc_l = title.casefold(), desc.casefold()
    if terms and any(t in title_l for t in terms):
        score += 12
    elif terms:
        tips.append("أدخل كلمة موضوع الفيديو في العنوان")
    if terms and any(t in desc_l for t in terms):
        score += 8
    elif terms:
        tips.append("أدخل كلمة موضوع الفيديو في الوصف")
    first2, rest = " ".join(tags[:2]), " ".join(tags[2:])
    if terms and any(t in first2 for t in terms):
        score += 10
    elif terms and any(t in rest for t in terms):
        score += 5
        tips.append("قدّم وسم الموضوع ضمن أول علامتين")
    elif terms:
        tips.append("أضف وسم الموضوع ضمن أول علامتين")
    if lang == "en":
        if title.casefold().startswith("ranking funniest") and len(title) <= POST_TITLE_MAX_CHARS:
            score += 20
        elif title.casefold().startswith("ranking"):
            score += 12
            tips.append("طابقه بصيغة Ranking Funniest {Topic} بحد ≤40 حرفاً")
        elif title:
            score += 6
            tips.append("ابدأ العنوان بـ Ranking Funniest")
        else:
            tips.append("العنوان فارغ")
    else:
        if title and len(title) <= 100:
            score += 20
        elif title:
            score += 10
            tips.append("قصّر عنوان النشر العربي")
        else:
            tips.append("العنوان فارغ")
    if desc.endswith(("?", "؟")) and not desc.endswith(("??", "؟؟", "?!")):
        score += 6
    elif desc:
        score += 2
        tips.append("اختم الوصف بعلامة استفهام واحدة ?/؟")
    if 0 < len(desc) <= DESC_MAX_CHARS:
        score += 5
    elif desc:
        tips.append("الوصف أطول من 125 حرفاً")
    norm_tags = normalize_hashtags(block.get("hashtags") or [])
    if "#ranking" in norm_tags and "#shorts" in norm_tags:
        score += 4
    return int(round(score)), tips, {"kw_chars": chars, "kw_count": count}

def _expand_keywords_gemini(client, types, block: dict, topic: str, lang: str) -> list[str] | None:
    """يطلب من Gemini توسيع الكلمات المفتاحية إلى 240–320 حرفاً. None عند أي فشل (fail-soft)."""
    try:
        title = one_line(block.get("post_title") or "")
        current = ", ".join(one_line(str(k)) for k in (block.get("keywords") or []))
        if lang == "ar":
            prompt = (f"وسّع قائمة الكلمات المفتاحية لفيديو Shorts عربي بعنوان \"{title}\" وموضوعه: {topic}. "
                      f"الكلمات الحالية: {current}. أعد فقط قائمة مفصولة بفواصل من 12–18 عبارة بحثية عربية "
                      f"يكتبها المشاهدون فعلاً (الأكثر تحديداً أولاً ثم الأعم)، بطول إجمالي 240–320 حرفاً. "
                      f"بلا هاشتاج وبلا ترقيم وبلا شرح.")
        else:
            prompt = (f"Expand SEO keywords for a YouTube Short titled \"{title}\" (topic: {topic}). "
                      f"Current keywords: {current}. Reply ONLY with a comma-separated list of 12-18 search phrases "
                      f"viewers actually type (most specific first, then broad), total length 240-320 characters. "
                      f"No hashtags, no quotes, no numbering.")
        text = ""
        for model in get_writer_models()[:2]:
            try:
                resp = client.models.generate_content(
                    model=model, contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="text/plain", temperature=0.4))
                text = (getattr(resp, "text", "") or "").strip()
                if text:
                    break
            except Exception:
                continue
        if not text:
            return None
        out, used = [], 0
        for piece in re.split(r"[,\n]", text):
            kw = one_line(piece.replace("#", "")).strip(" .\"'").casefold()
            cost = len(kw) + 3
            if kw and len(kw) >= 2 and kw not in out and not _blocked_word(kw, lang) \
                    and used + cost <= KEYWORDS_MAX_CHARS:
                out.append(kw)
                used += cost
        return out if len(", ".join(out)) >= SEO_KEYWORDS_MIN_CHARS else None
    except Exception:
        return None

def apply_seo_audit(client, types, parts: list) -> None:
    """يدقق بيانات النشر لكل جزء/لغة، يوسّع الكلمات القصيرة عبر Gemini عند الحاجة،
    ويطبع تقريراً مختصراً في الطرفية ويخزّن أسطره في الكتلة لملف titles.txt. fail-soft كلياً."""
    for idx, part in enumerate(parts or [], 1):
        if not isinstance(part, dict):
            continue
        for lang in ("en", "ar"):
            block = part.get(lang)
            if not isinstance(block, dict):
                continue
            topic = one_line(part.get(f"topic_{lang}") or "")
            try:
                score, tips, stats = seo_audit(block, topic, lang)
                if stats["kw_chars"] < SEO_KEYWORDS_MIN_CHARS or stats["kw_count"] < SEO_KEYWORDS_MIN_COUNT:
                    expanded = _expand_keywords_gemini(client, types, block, topic, lang)
                    if expanded:
                        block["keywords"] = expanded
                        score, tips, stats = seo_audit(block, topic, lang)
                        log(f"    [مدقق SEO] وُسّعت الكلمات المفتاحية ({lang.upper()} جزء {idx}) إلى {stats['kw_chars']} حرفاً")
                lines = [f"SEO_Score: {score}/100",
                         f"SEO_Tags_Length: {stats['kw_chars']} chars ({stats['kw_count']} keywords, target 240-320)"]
                if tips:
                    lines.append("SEO_Tips: " + "؛ ".join(tips))
                block["_seo_report"] = lines
                tip_txt = (" | نصائح: " + "؛ ".join(tips)) if tips else ""
                log(f"  [مدقق SEO] جزء {idx} {lang.upper()} | التقييم: {score}/100 | طول العلامات: {stats['kw_chars']} حرفاً{tip_txt}")
            except Exception as exc:  # noqa: BLE001
                log(f"    ! [مدقق SEO] تخطي ({lang} جزء {idx}): {str(exc)[:100]}")

def validate_result(data: dict, num_parts: int, expected_ids: set[str], history: dict | None = None,
                    slots: dict | None = None) -> list[str]:
    parts = data.get("parts")
    if not isinstance(parts, list):
        return ["الحقل الرئيسي 'parts' مفقود أو غير صالح"]
    if len(parts) != num_parts:
        return [f"عدد الأجزاء الناتجة ({len(parts)}) لا يطابق المطلوب ({num_parts})"]
    history = history or {}
    past = {l: {str(x).casefold() for x in history.get(l, [])} for l in ("en", "ar")}
    seen = {"en": set(), "ar": set()}
    openers = {"en": set(), "ar": set()}
    errors: list[str] = []
    all_ids: list[str] = []
    for idx, part in enumerate(parts, start=1):
        if not isinstance(part, dict):
            errors.append(f"[الجزء {idx}] بنية غير صالحة")
            continue
        absent = [k for k in ("ranking_order", "topic_en", "topic_ar", "en", "ar") if k not in part]
        if absent:
            errors.append(f"[الجزء {idx}] حقول مفقودة: {', '.join(absent)}")
            continue
        order = part["ranking_order"]
        for n in CLIP_NUMBERS:
            vid = str(order.get(str(n), "")).strip()
            if vid not in expected_ids:
                errors.append(f"[الجزء {idx}] معرّف غير صالح في المركز {n}: {vid}")
            all_ids.append(vid)
        for lang in ("en", "ar"):
            block = part[lang]
            if not isinstance(block, dict) or not isinstance(block.get("clips"), dict):
                errors.append(f"[الجزء {idx} - {lang}] بنية الكتلة غير صالحة")
                continue
            lack = [f for f in ("post_title", "post_description", "hashtags") if f not in block]
            if lack:
                errors.append(f"[الجزء {idx} - {lang}] حقول مفقودة: {', '.join(lack)}")
                continue
            dark = 0
            for n in CLIP_NUMBERS:
                raw = re.sub(r"\s+", " ", str(block["clips"].get(str(n), ""))).strip()
                block["clips"][str(n)] = raw
                text, emoji = split_label(raw)
                tag = f"[الجزء {idx} - {lang}] المقطع {n}"
                if not emoji:
                    errors.append(f"{tag} بلا إيموجي في النهاية: {raw}")
                if not text or len(text.split()) > MAX_LABEL_WORDS:
                    errors.append(f"{tag} يجب ألا يتجاوز {MAX_LABEL_WORDS} كلمات: {raw}")
                key = text.casefold()
                if key and (key in seen[lang] or key in past[lang]):
                    errors.append(f"{tag} تعليق مكرر أو سبق استخدامه: {raw}")
                seen[lang].add(key)
                bad = _blocked_word(raw, lang)
                if bad:
                    errors.append(f"{tag} كلمة حساسة '{bad}': {raw}")
                if any(e in raw for e in FORBIDDEN_EMOJIS):
                    errors.append(f"{tag} يحتوي إيموجي ممنوعاً: {raw}")
                dark += sum(raw.count(e) for e in DARK_EMOJIS)
            if dark > 1:
                errors.append(f"[الجزء {idx} - {lang}] إيموجي 💀/🪦 أكثر من مرة واحدة في الجزء")
            # ---- طول سطر الصوت: 7-10 كلمات حاملةً لسبب الترتيب وجسره (أو كل ما تسمح به سعة اللقطة) ----
            _voice = block.get("voice") if isinstance(block.get("voice"), dict) else {}
            for n in CLIP_NUMBERS:
                _spoken = one_line(_EMOJI_RE.sub("", str(_voice.get(str(n)) or "")).replace("\ufe0f", ""))
                _wc = len(re.findall(r"[\w'’-]*\w[\w'’-]*", _spoken))
                _slot_max = None
                if slots:
                    try:
                        _slot_max = int(slots[idx][lang][str(n)])
                    except Exception:
                        _slot_max = None
                _need = min(7, _slot_max) if _slot_max else 7
                if _wc < _need:
                    errors.append(f"[الجزء {idx} - {lang}] سطر الصوت {n} قصير ({_wc} كلمات؛ المطلوب ≥{_need} تحمل سبب الترتيب): {_spoken}")
                if _wc > VOICE_HARD_MAX_WORDS:
                    errors.append(f"[الجزء {idx} - {lang}] سطر الصوت {n} طويل ({_wc} كلمات؛ الحد {VOICE_HARD_MAX_WORDS}): {_spoken}")
            if not isinstance(block["hashtags"], list):
                errors.append(f"[الجزء {idx} - {lang}] hashtags يجب أن تكون قائمة")
                continue
            tags = [t for t in block["hashtags"] if isinstance(t, str) and t.strip()]
            if not 3 <= len(tags) <= 5:
                errors.append(f"[الجزء {idx} - {lang}] الهاشتاقات يجب أن تكون 3-5 (الحالي {len(tags)})")
            _tagset = {t.strip().casefold() for t in tags}
            if "#ranking" not in _tagset or "#shorts" not in _tagset:
                errors.append(f"[الجزء {idx} - {lang}] الهاشتاقات يجب أن تتضمن #ranking و#shorts دائماً")
            # ---- عنوان النشر ----
            title = one_line(block["post_title"])
            words = title.split()
            if lang == "en":
                # صيغة القناة الثابتة الوحيدة: Ranking Funniest {Topic} (Pt.N) ضمن الحد الأقصى وبلا the بعد Ranking
                if len(title) > POST_TITLE_MAX_CHARS or not re.match(r"^Ranking Funniest\b", title):
                    errors.append(f"[الجزء {idx} - en] post_title بصيغة Ranking Funniest {{Topic}} ≤{POST_TITLE_MAX_CHARS} حرفاً: {title}")
                if "#" in title or _count_emoji(title) > 1 or (_count_emoji(title) and not _EMOJI_END_RE.search(title)):
                    errors.append(f"[الجزء {idx} - en] post_title بلا هاشتاقات وبإيموجي واحد كحد أقصى في النهاية: {title}")
                opener = re.sub(r"\s*\(Pt\.\d+\)\s*$", "", title).casefold()
            else:
                if not 5 <= len(words) <= 11:
                    errors.append(f"[الجزء {idx} - {lang}] post_title يجب أن يكون 5-11 كلمة (المستهدف 7-9): {title}")
                if _count_emoji(title) != 1 or not _EMOJI_END_RE.search(title):
                    errors.append(f"[الجزء {idx} - {lang}] post_title يجب أن يحوي إيموجي واحداً بالضبط في النهاية: {title}")
                if ("#" in title or re.match(r"^(ranking|ترتيب)\b", title, re.IGNORECASE)
                        or re.search(r"\((part|الجزء)\s*\d+\)", title, re.IGNORECASE)):
                    errors.append(f"[الجزء {idx} - {lang}] post_title بلا هاشتاق/بادئة Ranking/(Part N): {title}")
                opener = " ".join(w.casefold() for w in words[:2])
            if opener in openers[lang]:
                errors.append(f"[الجزء {idx} - {lang}] عنوان/بداية post_title مكررة بين الأجزاء: {opener}")
            openers[lang].add(opener)
            # ---- الوصف: لا يُرفض إلا إن كان مفقوداً/شبه فارغ؛ الطول والهاشتاقات وغياب ? يصلحها normalize ----
            desc = one_line(block["post_description"])
            if len(desc) < 10:
                errors.append(f"[الجزء {idx} - {lang}] post_description مفقود أو قصير جداً ({len(desc)}): {desc}")
            meta = " ".join([title, desc, *map(str, block["hashtags"])])
            bad = _blocked_word(meta, lang)
            if bad:
                errors.append(f"[الجزء {idx} - {lang}] كلمة حساسة '{bad}' في العنوان/الوصف/الهاشتاقات")
    if len(all_ids) != len(expected_ids) or set(all_ids) != expected_ids:
        errors.append("يوجد تكرار أو نقص في توزيع المقاطع بين الأجزاء")
    return errors
# ---------------------------------------------------------------------------
# ذاكرة التعليقات (تمنع التكرار بين الدفعات)
# ---------------------------------------------------------------------------
def load_label_history() -> dict:
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return {"en": list(data.get("en", [])), "ar": list(data.get("ar", []))}
    except Exception:
        return {"en": [], "ar": []}
def save_label_history(parts: list[dict]) -> None:
    hist = load_label_history()
    for part in parts:
        for lang in ("en", "ar"):
            for n in CLIP_NUMBERS:
                hist[lang].append(split_label(part[lang]["clips"][str(n)])[0])
    hist = {k: v[-HISTORY_LIMIT:] for k, v in hist.items()}
    try:
        HISTORY_FILE.write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        log(f"    ! تعذّر حفظ سجل التعليقات: {exc}")
# ---------------------------------------------------------------------------
# الاستدعاء مع التبديل التلقائي بين النماذج
# ---------------------------------------------------------------------------
def _temp_for(model: str, wanted: float) -> float | None:
    # أجيال Gemini 3 وما بعدها: تُترك الحرارة الافتراضية
    return None if any(tag in model for tag in ("gemini-3", "gemini-4")) else wanted
def generate_json_with_fallback(client, models, contents, make_config, stage: str) -> dict:
    last: Exception | None = None
    for model in models:
        def _call(model=model):
            resp = client.models.generate_content(model=model, contents=contents, config=make_config(model))
            if not resp.text:
                raise ValueError("رد فارغ من النموذج")
            return parse_json(resp.text)
        try:
            log(f"    [{stage}] النموذج: {model}")
            return with_retry(f"{stage} ({model})", _call, retries=2)
        except Exception as exc:  # noqa: BLE001
            last = exc
            log(f"    ! تعذّر {model}: {str(exc)[:120]} -> الانتقال للنموذج التالي")
    raise RuntimeError(f"فشلت كل نماذج مرحلة {stage}: {last}")
OPENROUTER_MODEL = "google/gemma-4-31b-it:free"
def _openrouter_json(system: str, contents: list, stage: str = "كتابة النصوص") -> dict | None:
    """بديل كتابة أخير عبر OpenRouter/Gemma؛ يرجع None إن لم يُضبط OPENROUTER_API_KEY."""
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        return None
    model = (os.environ.get("OPENROUTER_MODEL") or OPENROUTER_MODEL).strip()
    payload = {"model": model, "temperature": 1.0, "response_format": {"type": "json_object"},
               "messages": [{"role": "system", "content": system},
                            {"role": "user", "content": "\n\n".join(str(c) for c in contents)}]}
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions",
                                 data=json.dumps(payload).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"})
    log(f"    [{stage}] OpenRouter: {model}")
    with urllib.request.urlopen(req, timeout=180) as resp:  # noqa: S310 - عنوان ثابت موثوق
        data = json.loads(resp.read().decode("utf-8"))
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    if not text:
        raise ValueError("رد فارغ من OpenRouter")
    return parse_json(text)
def _writer_generate(client, types, system: str, contents: list, extra: list,
                     cache_name: str = "", cached_model: str = "", cached_system: str = "") -> dict:
    """Gemini أولاً بكل نماذجه؛ وعند نفاد الحصة يأتي Gemma عبر OpenRouter في النهاية فقط.
    إن توفّر كاش سياقي صالح يُجرّب أولاً بنموذجه وحده مع البرومبت المختصر؛
    أي فشل فيه يرجع فوراً للمسار الكامل المعتاد (fail-soft بالكامل)."""
    if cache_name and cached_model and cached_system:
        try:
            return generate_json_with_fallback(
                client, [cached_model], contents + extra,
                lambda m: types.GenerateContentConfig(
                    system_instruction=cached_system, response_mime_type="application/json",
                    temperature=_temp_for(m, 1.0), cached_content=cache_name),
                "كتابة النصوص (كاش)")
        except Exception as exc:  # noqa: BLE001
            log(f"    ! توليد الكاش فشل ({str(exc)[:120]}) -> الوضع القياسي الكامل")
    try:
        return generate_json_with_fallback(
            client, get_writer_models(), contents + extra,
            lambda m: types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json",
                temperature=_temp_for(m, 1.0)),          # بدون seed عن قصد
            "كتابة النصوص")
    except Exception as exc:  # noqa: BLE001
        log(f"    ! فشلت كل نماذج Gemini للكتابة: {str(exc)[:120]} -> OpenRouter/Gemma كبديل أخير")
        try:
            data = _openrouter_json(system, contents + extra)
        except Exception:  # noqa: BLE001
            data = None
        if data is None:
            raise
        return data
def _clip_label(vid_id: str, meta: dict) -> str:
    dur = meta.get("duration_sec")
    head = f"Clip ID: {vid_id} | duration={dur:.1f}s | " if dur else f"Clip ID: {vid_id} | "
    return head + f"orientation={'HORIZONTAL' if meta.get('horizontal') else 'VERTICAL'}"
def analyze_batch(client, types, uploaded: dict, num_parts: int, clip_meta: dict) -> dict:
    expected_ids = set(uploaded)
    system = build_analysis_prompt(num_parts, len(uploaded))
    contents: list = [f"Here are {len(uploaded)} clips. Analyze them, split into {num_parts} parts of 5, and rank each part 5 -> 1:"]
    for vid_id, f in uploaded.items():
        contents += [_clip_label(vid_id, clip_meta.get(vid_id, {})), f]
    contents.append("Now produce the JSON exactly as specified.")
    models = get_analysis_models()
    feedback = ""
    for attempt in range(1, GENERATION_ATTEMPTS + 1):
        extra = [f"Fix these problems from your previous answer: {feedback}"] if feedback else []
        data = generate_json_with_fallback(
            client, models, contents + extra,
            lambda m: types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json",
                temperature=_temp_for(m, 0.3)),
            "تحليل بصري")
        errors = validate_analysis(data, num_parts, expected_ids, clip_meta)
        if not errors:
            return data
        feedback = "; ".join(errors)
        log(f"    ! التحليل خالف القواعد (محاولة {attempt}/{GENERATION_ATTEMPTS}): {feedback}")
    raise RuntimeError("فشل التحليل البصري: " + feedback)
# ---------------------------------------------------------------------------
# بوابة الجودة (Quality Gate)
# ---------------------------------------------------------------------------
def clip_quality(info: dict) -> float:
    try:
        return float(info["quality_score"])
    except (KeyError, TypeError, ValueError):
        return 0.35 * _score(info, "hook") + 0.45 * _score(info, "payoff") + 0.20 * _score(info, "shareability")
def _move_to_subdir(path: Path, folder: Path, dirname: str) -> Path:
    sub = folder / dirname
    sub.mkdir(exist_ok=True)
    dest = sub / path.name
    if dest.exists():
        dest = sub / f"{path.stem}_{int(time.time())}{path.suffix}"
    shutil.move(str(path), str(dest))
    return dest
def rerank_survivors(client, types, clips_analysis: dict, keep_ids: list[str],
                     num_parts: int, clip_meta: dict) -> dict:
    """استدعاء نصي فقط (بلا رفع فيديو) لإعادة التوزيع والترتيب بعد الرفض."""
    facts = {cid: {**clips_analysis[cid],
                   "orientation": "HORIZONTAL" if clip_meta.get(cid, {}).get("horizontal") else "VERTICAL"}
             for cid in keep_ids}
    system = build_rank_only_prompt(num_parts, len(keep_ids))
    contents = ["Clip facts (JSON):", json.dumps(facts, ensure_ascii=False), "Produce the JSON now."]
    expected = set(keep_ids)
    feedback = ""
    for attempt in range(1, GENERATION_ATTEMPTS + 1):
        extra = [f"Fix these problems from your previous answer: {feedback}"] if feedback else []
        data = generate_json_with_fallback(
            client, get_analysis_models(), contents + extra,
            lambda m: types.GenerateContentConfig(
                system_instruction=system, response_mime_type="application/json",
                temperature=_temp_for(m, 0.2)),
            "إعادة الترتيب")
        data["clips_analysis"] = {cid: clips_analysis[cid] for cid in keep_ids}
        errors = validate_analysis(data, num_parts, expected, clip_meta)
        if not errors:
            return data
        feedback = "; ".join(errors)
        log(f"    ! إعادة الترتيب خالفت القواعد (محاولة {attempt}/{GENERATION_ATTEMPTS}): {feedback}")
    raise RuntimeError("فشلت إعادة الترتيب: " + feedback)
def apply_quality_gate(client, types, analysis: dict, id_to_path: dict[str, Path],
                       clip_meta: dict, num_parts: int):
    """يحدد المقاطع < MIN_QUALITY_SCORE ويعيد التوزيع دونها.
    لا ينقل ملفات هنا؛ يعيد (analysis, id_to_path, num_parts, rejected_ids) والنقل يتم بعد نجاح البناء."""
    scores = {cid: clip_quality(analysis["clips_analysis"][cid]) for cid in id_to_path}
    rejected = [cid for cid, s in scores.items() if s < MIN_QUALITY_SCORE]
    if not rejected:
        return analysis, id_to_path, num_parts, []
    log(f"\n  [بوابة الجودة] مرفوض (< {MIN_QUALITY_SCORE}): " +
        ", ".join(f"{c}={scores[c]:.0f}" for c in rejected))
    survivors = [cid for cid in id_to_path if cid not in rejected]
    if len(survivors) < CLIPS_PER_VIDEO:
        raise RuntimeError(f"بعد الرفض بقي {len(survivors)} مقاطع فقط (< 5). "
                           f"خفّض MIN_QUALITY_SCORE أو أضف مقاطع.")
    new_parts = len(survivors) // CLIPS_PER_VIDEO
    top = set(sorted(survivors, key=lambda c: -scores[c])[: new_parts * CLIPS_PER_VIDEO])
    keep = [c for c in id_to_path if c in top]           # حافظ على ترتيب الأسماء
    leftovers = [c for c in survivors if c not in top]
    if leftovers:
        log("    [ملاحظة] تُركت في المجلد الرئيسي (لا تكمل جزءاً): " +
            ", ".join(id_to_path[c].name for c in leftovers))
    log(f"  [إعادة توزيع] {len(keep)} مقطع -> {new_parts} جزء/أجزاء ...")
    new_analysis = rerank_survivors(client, types, analysis["clips_analysis"], keep, new_parts, clip_meta)
    return new_analysis, {c: id_to_path[c] for c in keep}, new_parts, rejected
# ---------------------------------------------------------------------------
# مرحلة الكتابة
# ---------------------------------------------------------------------------
def _writer_input(analysis: dict) -> str:
    roles = {5: "OPENING HOOK", 4: "momentum", 3: "momentum", 2: "momentum", 1: "CLIMAX - do not spoil"}
    blocks = []
    for p_idx, part in enumerate(analysis["parts"], start=1):
        lines = [f"PART {p_idx}:"]
        for n in CLIP_NUMBERS:
            cid = part["ranking_order"][str(n)]
            facts = analysis["clips_analysis"].get(cid, {})
            facts = {**facts, "voice_slot": voice_slot(facts)}
            lines.append(f"  Rank #{n} [{roles[n]}] = {cid}: {json.dumps(facts, ensure_ascii=False)}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
def write_copy(client, types, analysis: dict, num_parts: int) -> dict:
    expected_ids = {cid for p in analysis["parts"] for cid in p["ranking_order"].values()}
    history = load_label_history()
    recent = load_recent_scripts()
    blocks = _load_writer_reference_blocks()
    system = build_writer_prompt(num_parts, history, recent, blocks=blocks)
    # كاش Gemini السياقي (اختياري وfail-soft): إن نجح تُبنى نسخة مختصرة من البرومبت بلا المراجع
    cache_name, cached_system = "", ""
    try:
        import cache_module as _cache_mod
        cache_name = _cache_mod.ensure_cache(client, get_writer_models()[0], _writer_reference_text(blocks))
    except Exception:
        cache_name = ""
    if cache_name:
        cached_system = build_writer_prompt(num_parts, history, recent, blocks=blocks, with_references=False)
    contents = [_writer_input(analysis), "Write the JSON now, exactly as specified."]
    models = get_writer_models()
    feedback = ""
    for attempt in range(1, GENERATION_ATTEMPTS + 1):
        extra = [f"Fix these problems from your previous answer: {feedback}"] if feedback else []
        data = _writer_generate(client, types, system, contents, extra,
                                cache_name, get_writer_models()[0], cached_system)
        wparts = data.get("parts")
        if not isinstance(wparts, list) or len(wparts) != num_parts or not all(isinstance(p, dict) for p in wparts):
            errors = [f"عدد الأجزاء يجب أن يكون {num_parts} وبنية كل جزء كائن JSON"]
        else:
            for wp, ap in zip(wparts, analysis["parts"]):   # الترتيب من المرحلة 1 لا يُمسّ
                wp["ranking_order"] = ap["ranking_order"]
                wp["ranking_reason_ar"] = ap.get("ranking_reason_ar", "")
                order = ap["ranking_order"]
                top = analysis["clips_analysis"].get(order["1"], {})
                wp["hook_peak_sec"] = top.get("peak_timestamp_sec")      # ذروة #1 لقص الهوك
                wp["hook_reaction_sec"] = reaction_start(top)
                wp["event_sec"] = {n: event_second(analysis["clips_analysis"].get(order[str(n)], {}))
                                   for n in CLIP_NUMBERS}
                wp["categories"] = [analysis["clips_analysis"].get(order[str(n)], {}).get("category")
                                    for n in CLIP_NUMBERS]
                wp["safety_risk"] = _part_safety_risk(wp, ap, analysis["clips_analysis"])
                wp["clip_scores"] = {str(n): round(clip_quality(analysis["clips_analysis"].get(order[str(n)], {})) / 10, 1)
                                     for n in CLIP_NUMBERS}
            slots = {}
            for _idx, _ap in enumerate(analysis["parts"], start=1):
                _order = _ap["ranking_order"]
                slots[_idx] = {_lang: {str(n): int(voice_slot(
                    analysis["clips_analysis"].get(_order[str(n)], {}))[f"max_words_{_lang}"])
                    for n in CLIP_NUMBERS} for _lang in ("en", "ar")}
            errors = validate_result(data, num_parts, expected_ids, history, slots)
        if not errors:
            for wp in data["parts"]:
                risk = bool(wp.get("safety_risk"))
                for lang in ("en", "ar"):
                    normalize_extras(wp[lang], lang, safety_risk=risk)
                title = wp["en"].get("post_title", "")
                topic_key = str(wp.get("topic_en", "")).casefold()
                seen_at = [r for r in recent if isinstance(r, dict)
                           and str(r.get("topic_key", "")).casefold() == topic_key]
                if title and not re.search(r"\(Pt\.\d+\)\s*$", title):
                    if re.match(r"^Ranking Funniest\b", title) and seen_at:
                        _t = f"{title} (Pt.{len(seen_at) + 1})"
                        if len(_t) <= POST_TITLE_MAX_CHARS:
                            wp["en"]["post_title"] = _t
            try:
                apply_seo_audit(client, types, data["parts"])
            except Exception as exc:  # noqa: BLE001
                log(f"    ! [مدقق SEO] تجاوز بأمان: {str(exc)[:100]}")
            return data
        feedback = "; ".join(errors)
        log(f"    ! الصياغة خالفت القواعد (محاولة {attempt}/{GENERATION_ATTEMPTS}): {feedback}")
    raise RuntimeError("فشلت مرحلة الكتابة: " + feedback)
# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
RECENT_SCRIPTS_FILE = Path(__file__).resolve().parent / "recent_scripts.json"
RISK_WORDS = ("danger", "خطر", "fall", "سقوط", "water", "pool", "sea", "ماء", "مسبح", "بحر",
              "vehicle", "car", "bike", "skateboard", "سيارة", "دراجة", "سكوتر")
def _part_safety_risk(wpart: dict, apart: dict, clips_analysis: dict) -> bool:
    """يكشف الخطر من وصف أي مقطع في الجزء (سقوط/ماء/مركبات/خطر)؛ يفضّل إشارة النموذج إن وُجدت."""
    try:
        if isinstance(wpart.get("safety_risk"), bool) and wpart["safety_risk"]:
            return True
    except Exception:
        pass
    blob = ""
    for cid in (apart.get("ranking_order") or {}).values():
        info = clips_analysis.get(cid, {}) or {}
        for k in ("description", "safety_notes", "peak_description", "title", "category"):
            v = info.get(k)
            if isinstance(v, str):
                blob += " " + v.lower()
    extra = str(apart.get("ranking_reason_ar") or "")[:0]
    return any(w in blob for w in RISK_WORDS)
def load_recent_scripts(limit: int = 10) -> list:
    try:
        data = json.loads(RECENT_SCRIPTS_FILE.read_text(encoding="utf-8"))
        return [r for r in data if isinstance(r, dict)][:limit] if isinstance(data, list) else []
    except Exception:
        return []
def save_recent_script(part_data: dict) -> None:
    """يحفظ آخر 10 عناوين/معايير محلياً لتجنّب تكرار الصيغة والمعيار في المرات القادمة."""
    try:
        rec = {"post_title_en": part_data.get("en", {}).get("post_title", ""),
               "topic_en": part_data.get("topic_en", ""),
               "topic_key": str(part_data.get("topic_en", "")).casefold(),
               "criterion": part_data.get("en", {}).get("ranking_notes", {}).get("1", {}).get("criterion", "")}
        items = [r for r in load_recent_scripts(100) if isinstance(r, dict)]
        items.append(rec)
        RECENT_SCRIPTS_FILE.write_text(json.dumps(items[-10:], ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as exc:
        log(f"    ! تعذّر حفظ recent_scripts.json: {exc}")
def load_dotenv_file() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

def find_projects_root() -> Path:
    env_dir = os.environ.get("RANKING_PROJECT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    for base in [Path.home() / "Desktop", Path.home() / "Downloads", Path.home() / "Documents", Path.cwd()]:
        cand = base / "Ranking_Project"
        if cand.is_dir():
            return cand.resolve()
    return (Path.home() / "Desktop" / "Ranking_Project").resolve()

def get_api_key() -> str:
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = os.environ.get(name, "").strip()
        if val:
            return val
    fail("لم أجد مفتاح GEMINI_API_KEY في البيئة أو ملف .env")
    return ""

def main() -> None:
    log("=" * 60)
    log("  Auto-Ranking Viral Factory (AI + Hook + CapCut Builder)")
    log("=" * 60)
    try:
        from google import genai
        from google.genai import types
    except ImportError:
        fail("المكتبة غير مثبتة. شغّل:  pip install -r requirements.txt")
    if ENABLE_COMPRESSION and not shutil.which("ffmpeg"):
        log("[تنبيه] أداة ffmpeg غير مثبتة (أعد فتح PowerShell إذا ثبتّها للتو).")
    load_dotenv_file()
    root = find_projects_root()
    folder = ask_batch_folder(root)
    confirm_existing_parts(folder)
    api_key = get_api_key()               # قبل التنظيف: لا ننتظر الترميز ثم نكتشف غياب المفتاح
    clean_to_source = prepare_clean_videos(folder)
    # من هنا يعمل السكربت على النسخ النظيفة (الضغط، الرفع، الهوك، CapCut)؛ والأصول لا تُمس
    id_to_path, num_parts = discover_batch_videos(list(clean_to_source))
    all_paths = dict(id_to_path)          # نسخة كاملة قبل بوابة الجودة
    client = genai.Client(api_key=api_key)
    log(f"\nبدء المعالجة: {folder.name}")
    log(f"  نماذج التحليل: {', '.join(get_analysis_models())}")
    log(f"  نماذج الكتابة: {', '.join(get_writer_models())}")
    uploaded: dict[str, object] = {}
    temp_dir = Path(tempfile.mkdtemp(prefix="ranking_ai_"))
    created_projects: list[str] = []
    out_success = False
    try:
        if not shutil.which("ffprobe"):
            log("[تنبيه] ffprobe غير موجود: لن يعمل فحص الاتجاه ولا التحقق من peak_timestamp_sec، ولن يُبنى الهوك.")
        clip_meta = {vid_id: probe_clip_meta(p) for vid_id, p in id_to_path.items()}
        for idx, (vid_id, orig_path) in enumerate(id_to_path.items(), start=1):
            ready_path = compress_video_for_ai(orig_path, temp_dir, idx)
            uploaded[vid_id] = upload_video(client, vid_id, orig_path.name, ready_path)
            log(f"  {orig_path.name} ... Ready")

        log(f"\n  [1/3] تحليل المقاطع وتوزيعها على {num_parts} أجزاء وترتيبها...")
        analysis = analyze_batch(client, types, uploaded, num_parts, clip_meta)
        analysis, id_to_path, num_parts, rejected_ids = apply_quality_gate(
            client, types, analysis, id_to_path, clip_meta, num_parts)
        for cid, info in analysis["clips_analysis"].items():
            safety = info.get("safety") if isinstance(info, dict) else None
            if isinstance(safety, dict) and safety.get("flag"):
                log(f"  [⚠ مراجعة يدوية] {cid}: {safety.get('note', '')}")

        log("  [2/3] كتابة التعليقات والعناوين (Gold Report)...")
        data = write_copy(client, types, analysis, num_parts)
        log("  [3/3] المؤثرات + بناء الأجزاء + الهوك + مشاريع CapCut ...")
        def ask_sfx(system, contents):
            return generate_json_with_fallback(
                client, get_writer_models(), contents,
                lambda m: types.GenerateContentConfig(
                    system_instruction=system, response_mime_type="application/json",
                    temperature=_temp_for(m, 0.3)),
                "اختيار المؤثرات")
        try:
            plan_sfx(root, analysis, data["parts"], id_to_path, ask_sfx, log)
        except Exception as exc:  # noqa: BLE001 - المؤثرات اختيارية ولا توقف البناء
            log(f"    ! تعذّر تجهيز المؤثرات: {str(exc)[:120]}")
        created_projects = organize_and_build_all(root, folder, id_to_path, data["parts"])
        save_label_history(data["parts"])   # بعد نجاح البناء فقط
        for _pd in data["parts"]:
            save_recent_script(_pd)

        # نقل الأصول بعد نجاح كل شيء (حتى لا تضيع الملفات عند أي فشل):
        # المستخدمة إلى _Originals والمرفوضة إلى _Rejected، فلا تُعالج مجدداً في التشغيل التالي
        for cid, dirname in [(c, ORIGINALS_DIRNAME) for c in id_to_path] + [(c, REJECTED_DIRNAME) for c in rejected_ids]:
            source = clean_to_source[all_paths[cid]]
            try:
                dest = _move_to_subdir(source, folder, dirname)
                if cid in rejected_ids:
                    all_paths[cid].unlink(missing_ok=True)      # النسخة النظيفة لم تعد لازمة
                    log(f"    [مرفوض] {source.name} -> {REJECTED_DIRNAME}/{dest.name}")
            except OSError as exc:
                log(f"    ! تعذّر نقل {source.name} إلى {dirname}: {exc}")
        out_success = True
    except KeyboardInterrupt:
        log("\nتم الإيقاف من المستخدم.")
        out_success = False
    except Exception as exc:  # noqa: BLE001
        log(f"\n[X] حدث خطأ: {exc}")
        out_success = False
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        if uploaded:
            log("\n  Cleaning up uploaded files ...")
            for vid_id, f in uploaded.items():
                try:
                    client.files.delete(name=f.name)  # type: ignore[attr-defined]
                except Exception as exc:  # noqa: BLE001
                    log(f"    ! تعذّر حذف {vid_id} المؤقت: {str(exc)[:100]}")
            log("  Cleanup ... Done")
    if out_success:
        log("\n" + "=" * 60)
        log("[OK] اكتمل بناء الأجزاء ومشاريع CapCut بنجاح!")
        log("=" * 60)
        if created_projects:
            ans = input("\nهل تريد تشغيل التصدير الآلي 100% من CapCut الآن؟ (Y/N): ").strip().lower()
            if ans in ("y", "yes", "ن", "نعم"):
                auto_export_capcut_projects(created_projects, EXPORT_TARGET_DIR)
            else:
                log("\nممتاز! افتح برنامج CapCut الآن وستجد المشاريع الجاهزة في القائمة الرئيسية:")
                for p in created_projects:
                    log(f"  - {p}")
        pause_and_exit(0)
    pause_and_exit(1)
if __name__ == "__main__":
    main()
