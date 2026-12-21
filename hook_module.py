# hook_module.py — v2 (ffmpeg + numpy فقط، بدون librosa)
import subprocess
from pathlib import Path
import numpy as np

SR = 16000
HOP_S = 0.02             # دقة المغلّف الصوتي 20ms
MOTION_FPS = 25
MOTION_SIDE = 96
FLAT_RATIO_AUDIO = 2.5   # (ذروة / وسيط) لاعتبار الصوت ذا ذروة واضحة
FLAT_RATIO_MOTION = 3.0
MIN_AUDIO_ABS = 0.01     # ~ -40dBFS: أقل منه نعتبره صمتاً
RISE_FRAC = 0.35         # بداية الحدث = أول لحظة تتجاوز 35% من ارتفاع الذروة
MAX_LOOKBACK_S = 0.8
AGREE_TOL_S = 0.5
MIN_HOOK_END_S = 0.8

VF_HOOK = ("scale=1080:1920:force_original_aspect_ratio=decrease,"
           "pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=60,format=yuv420p")


def _run(cmd):
    return subprocess.run(cmd, capture_output=True)


def _has_audio(video) -> bool:
    p = _run(["ffprobe", "-v", "error", "-select_streams", "a:0",
              "-show_entries", "stream=index", "-of", "csv=p=0", str(video)])
    return p.returncode == 0 and bool(p.stdout.strip())


def _duration(video):
    p = _run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
              "-of", "csv=p=0", str(video)])
    try:
        return float(p.stdout.decode().strip())
    except Exception:
        return None


def _audio_envelope(video, start, dur):
    p = _run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
              "-i", str(video), "-vn", "-ac", "1", "-ar", str(SR),
              "-f", "s16le", "-"])
    if p.returncode != 0 or not p.stdout:
        return None
    raw = p.stdout[: len(p.stdout) // 2 * 2]
    x = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(SR * HOP_S)
    m = len(x) // n
    if m < 8:
        return None
    x = x[: m * n].reshape(m, n)
    return np.sqrt((x ** 2).mean(axis=1))


def _motion_envelope(video, start, dur):
    p = _run(["ffmpeg", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
              "-i", str(video), "-an",
              "-vf", f"fps={MOTION_FPS},scale={MOTION_SIDE}:{MOTION_SIDE},format=gray",
              "-f", "rawvideo", "-"])
    if p.returncode != 0 or not p.stdout:
        return None
    fsz = MOTION_SIDE * MOTION_SIDE
    n = len(p.stdout) // fsz
    if n < 6:
        return None
    fr = np.frombuffer(p.stdout[: n * fsz], dtype=np.uint8).reshape(n, fsz).astype(np.float32)
    return np.abs(np.diff(fr, axis=0)).mean(axis=1)   # d[i] ↔ الزمن (i+1)/fps


def _smooth(x, k=3):
    return np.convolve(x, np.ones(k) / k, mode="same")


def _find_onset(env, step, flat_ratio, min_abs=0.0, offset=0.0):
    """يرجع زمن بداية الحدث نسبةً لبداية النافذة، أو None إن لم توجد ذروة واضحة."""
    if env is None or len(env) < 8:
        return None
    env = _smooth(env, 3)
    p = int(np.argmax(env))
    peak_v = float(env[p])
    base = float(np.median(env))
    if peak_v < min_abs or peak_v < flat_ratio * (base + 1e-6):
        return None
    thr = base + RISE_FRAC * (peak_v - base)
    lo = max(0, p - int(MAX_LOOKBACK_S / step))
    i = p
    while i > lo and env[i - 1] >= thr:
        i -= 1
    return i * step + offset


def refine_peak_ex(video, approx: float, window: float = 1.5,
                   use_audio: bool = True, use_motion: bool = True) -> dict:
    """يدقق توقيع Gemini ببداية الحدث (صوت ثم حركة). لا يرمي استثناءات أبداً."""
    video = Path(video)
    start = max(0.0, approx - window)
    span = 2 * window
    cands = {}

    try:
        if use_audio and _has_audio(video):
            t = _find_onset(_audio_envelope(video, start, span), HOP_S,
                            FLAT_RATIO_AUDIO, MIN_AUDIO_ABS)
            if t is not None:
                cands["audio"] = start + t
    except Exception:
        pass
    try:
        if use_motion:
            t = _find_onset(_motion_envelope(video, start, span), 1.0 / MOTION_FPS,
                            FLAT_RATIO_MOTION, 0.0, offset=1.0 / MOTION_FPS)
            if t is not None:
                cands["motion"] = start + t
    except Exception:
        pass

    if "audio" in cands and "motion" in cands:
        a, m = cands["audio"], cands["motion"]
        if abs(a - m) <= AGREE_TOL_S:
            peak, source, conf = a, "audio+motion", "high"
        else:
            peak = min((a, m), key=lambda v: abs(v - approx))
            source, conf = ("audio" if peak == a else "motion"), "medium"
    elif "audio" in cands:
        peak, source, conf = cands["audio"], "audio", "medium"
    elif "motion" in cands:
        peak, source, conf = cands["motion"], "motion", "low"
    else:
        peak, source, conf = approx, "gemini", "low"

    dur = _duration(video)
    peak = max(0.0, min(peak, dur) if dur else peak)
    return {"peak": round(float(peak), 3), "source": source, "confidence": conf,
            "delta": round(float(peak) - approx, 3), "candidates": cands}


def refine_peak(video, approx: float, window: float = 1.5) -> float:
    """توافق مع التوقيع القديم."""
    return refine_peak_ex(video, approx, window)["peak"]


def make_hook(video, peak: float, out, length: float = 2.0, stop_before: float = 0.2) -> float:
    """يقص length ثانية تنتهي قبل الذروة بـ stop_before. يرمي ValueError إن كانت الذروة مبكرة."""
    video, out = Path(video), Path(out)
    end = peak - stop_before
    if end < MIN_HOOK_END_S:
        raise ValueError(f"الذروة مبكرة جداً ({peak:.2f}s): لا لقطات كافية قبلها")
    start = max(0.0, end - length)
    dur = end - start

    cmd = ["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.3f}", "-i", str(video),
           "-t", f"{dur:.3f}", "-vf", VF_HOOK,
           "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"]
    if _has_audio(video):
        cmd += ["-c:a", "aac", "-ar", "48000", "-b:a", "192k",
                "-af", f"afade=t=out:st={max(0.0, dur - 0.04):.3f}:d=0.04"]
    else:
        cmd += ["-an"]
    cmd += ["-movflags", "+faststart", str(out)]

    p = _run(cmd)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg فشل: " + p.stderr.decode(errors="ignore")[-400:])
    return dur