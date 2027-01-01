# -*- coding: utf-8 -*-
"""التعليق الصوتي: توليد (Kokoro للإنجليزية، edge-tts للعربية)، وتنظيف، وجدولة، وخفض الخلفية، وملف srt.

توقيت الكلمات يأتي من محرك الصوت نفسه، فلا حاجة إلى faster-whisper.
كل الأزمنة بالثواني. فكرة الخفض بمنحدر قصير حول الكلام مستوحاة من alimaandev/shortube (MIT).
"""
from __future__ import annotations
import asyncio
import os
import re
import subprocess
import wave
from pathlib import Path

import numpy as np

RATE = 48000
KOKORO_REPO = "hexgrad/Kokoro-82M"
KOKORO_RATE = 24000
KOKORO_SPEED = 1.16            # إلقاء أسرع من الطبيعي بنسبة 15-20% لإيقاع Shorts
EDGE_RATE = "+16%"
KOKORO_TOP_BOOST = 1.07        # حماس المركز الأول (#1): سرعة أعلى قليلاً
EDGE_TOP_RATE = "+24%"
EDGE_TOP_PITCH = "+6Hz"
DEFAULT_VOICES = {"kokoro_en": "am_michael", "edge_en": "en-US-AndrewNeural", "edge_ar": "ar-EG-ShakirNeural"}
LOUDNORM_FILTER = "loudnorm=I=-14:TP=-1.5:LRA=11"  # تطبيع ملفات التعليق فقط (لا الفيديو النهائي ولا الموسيقى)
# تنويع الأداء حسب نوع المقطع (Dynamic Voice Casting) مع إبقاء الافتراضي احتياطياً دائماً
ENERGETIC_CATS = {"FAIL_FUNNY", "EPIC_REACTION", "SKILL_IMPRESSIVE"}  # حماسي وسريع: رياضة وسقطات
WARM_CATS = {"CUTE_WHOLESOME", "KID_AND_ANIMAL", "ANIMAL_FUNNY"}      # دافئ ومرح: أطفال وحيوانات
KOKORO_CAST = {"energetic": "am_puck", "warm": "af_bella"}
EDGE_CAST = {"en": {"energetic": "en-US-ChristopherNeural", "warm": "en-US-AriaNeural"},
             "ar": {"energetic": None, "warm": "ar-EG-SalmaNeural"}}
EDGE_AR_ENERGETIC_RATE = "+22%"    # العربية الحماسية: نفس الصوت الافتراضي بإيقاع أسرع ونبرة أعلى
EDGE_AR_ENERGETIC_PITCH = "+4Hz"
def _cast_kind(category) -> str:
    cat = str(category or "").strip().upper()
    return "energetic" if cat in ENERGETIC_CATS else "warm" if cat in WARM_CATS else "default"

VOICE_PEAK_DB = -4.0          # بين -6 و -3
DUCK_LEVEL_DB = -20.0         # ذروة الخلفية أثناء الكلام
DUCK_RAMP_SEC = 0.12
SILENCE_FLOOR_DB = -40.0      # نسبة إلى ذروة المقطع الصوتي
SILENCE_PAD_SEC = 0.04        # المتبقي من الصمت على الطرفين (المطلوب أقل من 0.1)
MAX_INTERNAL_SILENCE_SEC = 0.1  # أطول صمت داخلي يُبقى بين الكلمات؛ ما زاد يُقصّ لإيقاع حيوي

GAP_BEFORE_EVENT_SEC = 0.5    # ينتهي الكلام قبل المؤثر بنصف ثانية
START_DELAY_SEC = 0.1
EARLY_START_SEC = 0.2         # أقصى بداية مبكرة داخل الفاصل الأسود الذي يسبق المقطع
SFX_TAIL_SEC = 1.2            # أقل ما يبقى من المؤثر قبل كلام يأتي بعده
MAX_TEMPO = 1.2

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2190-\u2BFF\ufe0f\u200d]")
_SENTENCE_END = re.compile(r"[.!?؟…]+$")
_VOICE_CLEAN = "highpass=f=80,acompressor=threshold=-20dB:ratio=3:attack=5:release=80"


def _db(value: float) -> float:
    return 10 ** (value / 20)


def spoken_text(text: str, lang: str) -> str:
    """نص جاهز للنطق: بلا إيموجي، و #1 تُقرأ كلمات، والنقاط الثلاث رمز وقفة واحد يفهمه Kokoro."""
    text = re.sub(r"#\s*1\b", "number one" if lang == "en" else "المركز الأول", text)
    text = re.sub(r"\.{2,}", "…", _EMOJI.sub("", text)).replace("#", "")
    return re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# محركات الصوت: كل محرك يكتب ملفاً خاماً ويعيد [(كلمة, بداية, نهاية)]
# ---------------------------------------------------------------------------
_kokoro = None


def _write_wav(path: Path, samples: np.ndarray, rate: int = RATE) -> None:
    """samples: عينات -1..1 بشكل (n,) أو (n, قنوات)."""
    channels = 1 if samples.ndim == 1 else samples.shape[1]
    with wave.open(str(path), "wb") as fh:
        fh.setnchannels(channels)
        fh.setsampwidth(2)
        fh.setframerate(rate)
        fh.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())


def _kokoro_words(tokens, offset: float) -> list[tuple]:
    """يجمع رموز Kokoro (do + n't + !) في كلمات؛ علامات الترقيم لا تمدّ زمن الكلمة لأنها وقفة."""
    words, text, spans = [], "", []
    for i, t in enumerate(tokens or []):
        text += t.text
        if re.search(r"\w", t.text):
            spans.append((t.start_ts, t.end_ts))
        if t.whitespace or i == len(tokens) - 1:
            if spans:
                start, end = spans[0][0], spans[-1][1]
                words.append((text, *(None if x is None else x + offset for x in (start, end))))
            elif words:                                    # علامة منفصلة: تلتصق بالكلمة السابقة
                words[-1] = (words[-1][0] + text, *words[-1][1:])
            text, spans = "", []
    return words


def _synth_kokoro(text: str, lang: str, raw: Path, boost: bool = False, kind: str = "default") -> list[tuple]:
    global _kokoro
    if _kokoro is None:
        from kokoro import KPipeline      # يُحمَّل عند الحاجة فقط: torch ثقيل، والنموذج يُنزَّل أول مرة
        _kokoro = KPipeline(lang_code="a", repo_id=KOKORO_REPO, device="cpu")
    default_voice = os.environ.get("KOKORO_VOICE", "").strip() or DEFAULT_VOICES["kokoro_en"]
    voice = default_voice
    if kind in KOKORO_CAST:   # صوت النوع (حماسي/دافئ) مع تجاوز اختياري بالبيئة، والافتراضي احتياطياً
        voice = os.environ.get(f"KOKORO_VOICE_{kind.upper()}", "").strip() or KOKORO_CAST[kind]
    speed = KOKORO_SPEED * (KOKORO_TOP_BOOST if boost else 1.0)
    def _run(v: str):
        chunks, words, offset = [], [], 0.0
        for result in _kokoro(text, voice=v, speed=speed):
            if result.audio is None:
                continue
            chunks.append(np.asarray(result.audio, dtype=np.float32).reshape(-1))
            words += _kokoro_words(result.tokens, offset)
            offset += len(chunks[-1]) / KOKORO_RATE
        return chunks, words
    try:
        chunks, words = _run(voice)
    except Exception:
        if voice == default_voice:
            raise
        chunks, words = _run(default_voice)
    if not chunks:
        raise RuntimeError("Kokoro لم يُخرج صوتاً")
    _write_wav(raw, np.concatenate(chunks), KOKORO_RATE)
    return words


def _synth_edge(text: str, lang: str, raw: Path, boost: bool = False, kind: str = "default") -> list[tuple]:
    import edge_tts
    voice = os.environ.get(f"EDGE_VOICE_{lang.upper()}", "").strip() or DEFAULT_VOICES[f"edge_{lang}"]
    cast_voice = (EDGE_CAST.get(lang) or {}).get(kind)   # صوت النوع إن وُجد، وإلا الافتراضي
    if cast_voice:
        voice = os.environ.get(f"EDGE_VOICE_{lang.upper()}_{kind.upper()}", "").strip() or cast_voice
    if boost:
        rate, pitch = EDGE_TOP_RATE, EDGE_TOP_PITCH
    elif kind == "energetic" and lang == "ar":
        rate, pitch = EDGE_AR_ENERGETIC_RATE, EDGE_AR_ENERGETIC_PITCH
    else:
        rate, pitch = EDGE_RATE, "+0Hz"
    words: list[tuple] = []

    async def run() -> None:
        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch,
                                                 boundary="WordBoundary").stream():
            if chunk["type"] == "audio":
                audio.extend(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start = chunk["offset"] / 1e7
                words.append((chunk["text"], start, start + chunk["duration"] / 1e7))
        raw.write_bytes(bytes(audio))
    asyncio.run(run())
    return words


ENGINES = {"en": (("Kokoro-82M", _synth_kokoro), ("edge-tts", _synth_edge)),
           "ar": (("edge-tts", _synth_edge),)}


# ---------------------------------------------------------------------------
# معالجة الصوت
# ---------------------------------------------------------------------------
def _decode(path: Path, channels: int, filters: str = "", start: float = 0.0) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-i", str(path), "-vn",
           *(["-af", filters] if filters else []), "-ac", str(channels), "-ar", str(RATE), "-f", "f32le", "-"]
    out = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL).stdout
    return np.frombuffer(out[: len(out) // (4 * channels) * 4 * channels], dtype="<f4").reshape(-1, channels)


def _align_words(text: str, timed: list[tuple], duration: float) -> list[dict]:
    """يعيد كلمات النص الأصلي (بترقيمها) بتوقيت المحرك؛ وإن غاب التوقيت يُقدَّر حسب طول الكلمة."""
    source: list[str] = []
    for w in text.split():
        if re.search(r"\w", w) or not source:
            source.append(w)
        else:
            source[-1] += w
    if timed and all(s is not None and e is not None and e > s for _, s, e in timed):
        names = source if len(source) == len(timed) else [w for w, _, _ in timed]
        return [{"text": n, "start": s, "end": e} for n, (_, s, e) in zip(names, timed)]
    weights = np.cumsum([0] + [len(w) + 1 for w in source], dtype=float)
    edges = weights / weights[-1] * duration
    return [{"text": w, "start": float(a), "end": float(b)} for w, a, b in zip(source, edges, edges[1:])]


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as fh:
            return fh.getnframes() / max(1, fh.getframerate())
    except Exception:
        return 0.0


def _loudnorm_file(path: Path, log=print) -> None:
    """تطبيع loudnorm (-14 LUFS) لملف التعليق المستقل فقط — لا الفيديو ولا الموسيقى (يبقى الـ Ducking سليماً).
    عند أي فشل أو تغيّر جوهري في المدة يُبقى الأصل؛ توقيت الكلمات محفوظ (VOICE_LOUDNORM=0 للإلغاء)."""
    if os.environ.get("VOICE_LOUDNORM", "1").strip().casefold() in ("0", "no", "off", "false"):
        return
    before = _wav_duration(path)
    tmp = path.with_name(path.stem + "_loudnorm.wav")
    try:
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(path), "-af", LOUDNORM_FILTER,
                        "-ar", str(RATE), "-c:a", "pcm_s16le", str(tmp)],
                       check=True, timeout=120, stdin=subprocess.DEVNULL)
    except Exception as exc:  # noqa: BLE001 - الصوت إضافة اختيارية التطبيع
        log(f"    ! loudnorm فشل ({path.name}): {type(exc).__name__}؛ يُبقى الصوت كما هو")
        tmp.unlink(missing_ok=True)
        return
    after = _wav_duration(tmp)
    if before <= 0 or after <= 0 or abs(after - before) > 0.05:
        log(f"    ! loudnorm غيّر مدة {path.name} ({before:.2f}s -> {after:.2f}s)؛ يُرفض حمايةً لتوقيت الكلمات")
        tmp.unlink(missing_ok=True)
        return
    tmp.replace(path)


def finish_voice(raw: Path, out: Path, text: str, timed: list[tuple], log=print) -> dict:
    """قص الصمت من الطرفين + ضغط خفيف + ذروة ثابتة عند VOICE_PEAK_DB، مع إزاحة توقيت الكلمات بنفس القدر."""
    pcm = _decode(raw, 1, _VOICE_CLEAN)[:, 0]
    peak = float(np.abs(pcm).max()) if len(pcm) else 0.0
    if peak < 1e-3:
        raise RuntimeError("ملف صوتي صامت أو تالف")
    words = _align_words(text, timed, len(pcm) / RATE)
    # قصّ الصمت الداخلي الطويل (>0.1s) بين الكلمات مع إعادة ضبط توقيت الكلمات على الزمن الجديد
    silent = np.abs(pcm) <= peak * _db(SILENCE_FLOOR_DB)
    if silent.any():
        keep = np.ones(len(pcm), dtype=bool)
        max_run = int(MAX_INTERNAL_SILENCE_SEC * RATE)
        edges = np.flatnonzero(np.diff(np.concatenate(([0], silent.view(np.int8), [0]))))
        for a, b in zip(edges[0::2], edges[1::2]):
            if b - a > max_run:   # يُبقى 0.1s كحد أقصى إجمالي من الصمت (نصفها قبل القطع ونصفها بعده)
                keep[a + max_run // 2:b - (max_run - max_run // 2)] = False
        if not keep.all():
            cum = np.concatenate(([0], np.cumsum(keep)))   # cum[s] = عينات محفوظة قبل الموضع s
            def _remap(t: float) -> float:
                return float(cum[min(max(int(round(t * RATE)), 0), len(pcm))]) / RATE
            for w in words:
                w["start"], w["end"] = _remap(w["start"]), _remap(w["end"])
            pcm = pcm[keep]
            peak = float(np.abs(pcm).max()) if len(pcm) else peak
    loud = np.flatnonzero(np.abs(pcm) > peak * _db(SILENCE_FLOOR_DB))
    pad = int(SILENCE_PAD_SEC * RATE)
    first, last = max(0, loud[0] - pad), min(len(pcm), loud[-1] + 1 + pad)
    pcm = pcm[first:last] * (_db(VOICE_PEAK_DB) / peak)
    fade = min(len(pcm) // 2, int(0.005 * RATE))
    pcm[:fade] *= np.linspace(0, 1, fade)
    pcm[-fade:] *= np.linspace(1, 0, fade)
    _write_wav(out, pcm)
    _loudnorm_file(out, log)   # تطبيع مستوى التعليق فقط قبل الإدراج في القالب
    lead, duration = first / RATE, len(pcm) / RATE
    for w in words:
        w["start"], w["end"] = (min(max(0.0, w[k] - lead), duration) for k in ("start", "end"))
    return {"path": out, "duration": duration, "text": text, "words": words}


def synthesize(lines: dict[str, str], lang: str, out_dir: Path, log=print,
               categories: dict[str, str] | None = None) -> dict[str, dict]:
    """يولّد كل أسطر اللغة بمحرك واحد (الصوت الافتراضي)، مع تنويع أداء اختياري حسب نوع كل مقطع
    (categories: {المفتاح: فئة المحتوى}) — الافتراضي يبقى احتياطياً دائماً. فشل المحرك ينقل اللغة كلها للبديل."""
    texts = {k: spoken_text(t, lang) for k, t in lines.items()}
    texts = {k: t for k, t in texts.items() if re.search(r"\w", t)}
    if not texts:
        return {}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, engine in ENGINES[lang]:
        result = {}
        raw = out_dir / "_raw.tmp"
        try:
            for key, text in texts.items():
                kind = _cast_kind((categories or {}).get(str(key)))   # أداء حسب نوع المقطع (حماسي/دافئ/افتراضي)
                timed = engine(text, lang, raw, boost=(key == "1"), kind=kind)   # ذروة الحماس عند المركز الأول
                result[key] = finish_voice(raw, out_dir / f"voice_{key}.wav", text, timed, log)
            log(f"    [صوت {lang.upper()}] {len(result)} مقاطع عبر {name}")
            return result
        except Exception as exc:  # noqa: BLE001 - الصوت إضافة: فشله لا يوقف بناء المشروع
            log(f"    ! [صوت {lang.upper()}] تعذّر {name}: {type(exc).__name__}: {str(exc)[:140]}")
        finally:
            raw.unlink(missing_ok=True)
    log(f"    ! [صوت {lang.upper()}] سيُبنى المشروع بلا تعليق صوتي.")
    return {}


# ---------------------------------------------------------------------------
# الجدولة
# ---------------------------------------------------------------------------
def _speed_up(voice: dict, tempo: float) -> dict:
    out = voice["path"].with_name(f"{voice['path'].stem}_x{tempo:.2f}.wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(voice["path"]), "-af", f"atempo={tempo:.4f}",
                    "-c:a", "pcm_s16le", str(out)], check=True, stdin=subprocess.DEVNULL)
    return {**voice, "path": out, "duration": voice["duration"] / tempo,
            "words": [{**w, "start": w["start"] / tempo, "end": w["end"] / tempo} for w in voice["words"]]}


def _place(need: float, prefer: float, windows: list[tuple[float, float]]) -> tuple[float, float] | None:
    """(البداية، السرعة) لأول نافذة تتسع للكلام بسرعته الطبيعية، وإلا بتسريع لا يتجاوز MAX_TEMPO."""
    for limit in (1.0, MAX_TEMPO):
        for lo, hi in windows:
            tempo = max(1.0, need / max(hi - lo, 1e-6))
            if tempo <= limit:
                return max(lo, min(prefer, hi - need / tempo)), tempo
    return None


def schedule(voices: dict[str, dict], clips: dict[int, tuple[float, float]], gap: float, hook_sec: float,
             sfx_plan: list[dict], events: dict[int, float], log=print) -> list[dict]:
    """يضع كل سطر في مقطعه: قبل المؤثر بنصف ثانية، وإلا بعده. لا يتداخل مع المؤثر؛ وما لا يتسع يُترك.

    clips: {المركز: (البداية، المدة)} على التايم لاين. events: لحظة الحدث داخل المقطع إن لم يكن له مؤثر.
    """
    placed = []
    if hook_sec and "hook" in voices:
        spot = _place(voices["hook"]["duration"], 0.05, [(0.05, hook_sec + gap / 2)])
        if spot:
            placed.append(("hook", *spot))
        else:
            log("    ! سطر الهوك الصوتي أطول من الهوك؛ تم تخطيه.")
    for rank, (start, dur) in clips.items():
        voice = voices.get(str(rank))
        if voice is None:
            continue
        cues = sorted((c["time"], min(c["full_sec"] - c["lead_in_sec"], SFX_TAIL_SEC))
                      for c in sfx_plan if c["rank"] == rank)
        if not cues and events.get(rank) is not None:
            cues = [(events[rank], 0.6)]
        windows, cursor = [], max(0.0, start - min(EARLY_START_SEC, gap / 2))
        for t, tail in cues:
            windows.append((cursor, start + t - GAP_BEFORE_EVENT_SEC))
            cursor = start + t + tail + 0.1
        windows.append((cursor, start + dur))
        spot = _place(voice["duration"], start + START_DELAY_SEC, windows)
        if spot is None:
            log(f"    ! تعليق #{rank} ({voice['duration']:.1f}s) لا يتسع حول لحظة الحدث؛ تُرك بلا صوت.")
            continue
        placed.append((str(rank), *spot))
    items = []
    for key, at, tempo in placed:
        voice = _speed_up(voices[key], tempo) if tempo > 1.01 else voices[key]
        items.append({**voice, "key": key, "start": at, "end": at + voice["duration"],
                      "words": [{**w, "start": at + w["start"], "end": at + w["end"]} for w in voice["words"]]})
    return sorted(items, key=lambda v: v["start"])


# ---------------------------------------------------------------------------
# خفض الخلفية أثناء الكلام
# ---------------------------------------------------------------------------
def _duck(pcm: np.ndarray, windows: list[tuple[float, float]], volume: float) -> np.ndarray:
    """يخفض ذروة الخلفية إلى DUCK_LEVEL_DB داخل النوافذ فقط، بمنحدر قصير، ثم يعيدها كما كانت."""
    env = np.ones(len(pcm), dtype=np.float32)
    t = np.arange(len(pcm)) / RATE
    for a, b in windows:
        part = np.abs(pcm[max(0, int(a * RATE)): max(0, int(b * RATE))])
        if not part.size:
            continue
        level = float(np.percentile(part, 99.5)) * volume
        gain = min(1.0, _db(DUCK_LEVEL_DB) / max(level, 1e-6))
        env = np.minimum(env, np.interp(t, [a - DUCK_RAMP_SEC, a, b, b + DUCK_RAMP_SEC], [1, gain, gain, 1]))
    return pcm * env[:, None]


def duck_clip(src: Path, dst: Path, windows: list[tuple[float, float]]) -> Path:
    """نسخة من المقطع بصوت مخفوض أثناء الكلام؛ الصورة تُنسخ كما هي بلا إعادة ترميز. يعيد src إن لم يلزم شيء."""
    pcm = _decode(src, 2, "aresample=async=1:first_pts=0")
    if not windows or not len(pcm):
        return src
    dst.parent.mkdir(parents=True, exist_ok=True)
    wav = dst.with_suffix(".tmp.wav")
    try:
        _write_wav(wav, _duck(pcm, windows, 1.0))
        res = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-map_metadata", "-1", "-fflags", "+bitexact",
             "-flags:a", "+bitexact", "-movflags", "+faststart", str(dst)],
            capture_output=True, stdin=subprocess.DEVNULL)
        return dst if res.returncode == 0 and dst.stat().st_size > 0 else src
    finally:
        wav.unlink(missing_ok=True)


def music_bed(src: Path, start: float, total: float, volume: float,
              windows: list[tuple[float, float]], dst: Path) -> Path | None:
    """موسيقى القالب بطول الفيديو (تتكرر من نفس نقطة القص) ومخفوضة أثناء الكلام؛ None إن تعذرت قراءتها."""
    pcm = _decode(src, 2, start=start) if src.is_file() else np.zeros((0, 2))
    if len(pcm) < RATE // 2:
        return None
    size = int(round(total * RATE))
    dst.parent.mkdir(parents=True, exist_ok=True)
    _write_wav(dst, _duck(np.tile(pcm, (size // len(pcm) + 1, 1))[:size], windows, volume))
    return dst


# ---------------------------------------------------------------------------
# الترجمة
# ---------------------------------------------------------------------------
def _groups(words: list[dict], max_words: int, max_chars: int, breaks: re.Pattern) -> list[list[dict]]:
    out: list[list[dict]] = []
    for w in words:
        last = out[-1] if out else None
        if (last and len(last) < max_words and not breaks.search(last[-1]["text"])
                and sum(len(x["text"]) + 1 for x in last) + len(w["text"]) <= max_chars):
            last.append(w)
        else:
            out.append([w])
    return out


def captions(items: list[dict], per_group: int = 2) -> list[dict]:
    """كابشن الشاشة: كلمة أو كلمتان معاً [{text, start, end}]، ويبقى حتى الكلمة التالية إن كانت قريبة."""
    out = []
    for item in items:
        groups = _groups(item["words"], per_group, 16, re.compile(r"[.!?؟…,،:]+$"))
        for g, nxt in zip(groups, [*groups[1:], None]):
            end = nxt[0]["start"] if nxt and nxt[0]["start"] - g[-1]["end"] < 0.4 else g[-1]["end"] + 0.1
            text = re.sub(r"[.…,،:;]+$", "", " ".join(w["text"] for w in g))
            if end - g[0]["start"] >= 0.05 and text:
                out.append({"text": text, "start": g[0]["start"], "end": end,
                            "words": [dict(w) for w in g]})
    return out


def _stamp(sec: float) -> str:
    ms = max(0, round(sec * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def srt_text(items: list[dict]) -> str:
    """ترجمة للرفع في استوديو يوتيوب: جمل قصيرة بتوقيت الكلام الفعلي على التايم لاين النهائي."""
    blocks = []
    for item in items:
        for g in _groups(item["words"], 8, 42, _SENTENCE_END):
            line = " ".join(w["text"] for w in g).replace("…", "...")
            blocks.append(f"{len(blocks) + 1}\n{_stamp(g[0]['start'])} --> {_stamp(g[-1]['end'])}\n{line}\n")
    return "\n".join(blocks)
