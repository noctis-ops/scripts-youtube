"""
تحليل طاقة الصوت والحركة لاكتشاف القفزات ولحظات الذروة داخل مقطع قصير.

منطق الصوت (تطبيع p50→p95، وخلط 0.76 طاقة + 0.24 قفزة، ومكافأة تزامن الإشارات +0.10، ودمج اللحظات
المتقاربة) مقتبس بتكييف من HighlightMiner (MIT): https://github.com/jekku0966/HighlightMiner
ذلك المستودع لا يحلل الحركة؛ إشارة الحركة (فرق الإطارات) مضافة هنا.
"""
import subprocess
import numpy as np

RATE, SIDE = 16000, 64


def _decode(path, args, dtype):
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), *args, "-"], capture_output=True).stdout
    return np.frombuffer(out[: len(out) // dtype().itemsize * dtype().itemsize], dtype=dtype).astype(np.float32)


def _robust_scale(values, min_span):
    """تطبيع 0..1؛ min_span يمنع تضخيم الضجيج الثابت إلى ذروة وهمية."""
    p50, p95 = np.percentile(values, [50, 95])
    return np.clip((values - p50) / max(min_span, p95 - p50), 0.0, 1.0)


def audio_score(path, step=0.1):
    pcm, n = _decode(path, ["-vn", "-ac", "1", "-ar", str(RATE), "-f", "s16le"], np.int16) / 32768.0, int(RATE * step)
    if len(pcm) < 4 * n:
        return np.zeros(0)
    rms = np.sqrt((pcm[: len(pcm) // n * n].reshape(-1, n) ** 2).mean(axis=1))
    db = 20.0 * np.log10(np.maximum(rms, 1e-3))                       # أرضية -60dBFS
    onset = np.maximum(0.0, np.diff(db, prepend=db[0]))
    return 0.76 * _robust_scale(db, 6.0) + 0.24 * _robust_scale(onset, 6.0)


def motion_score(path, step=0.1):
    vf = f"fps={1 / step:g},scale={SIDE}:{SIDE},format=gray"
    px = _decode(path, ["-an", "-vf", vf, "-f", "rawvideo"], np.uint8)
    frames = px[: len(px) // SIDE**2 * SIDE**2].reshape(-1, SIDE**2)
    if len(frames) < 4:
        return np.zeros(0)
    return _robust_scale(np.abs(np.diff(frames, axis=0, prepend=frames[:1])).mean(axis=1), 4.0)


def find_highlights(path, step=0.1, min_score=0.5, merge_gap_sec=0.8, limit=5):
    """يعيد أقوى اللحظات [{time, score, audio, motion}] مرتبة زمنياً."""
    audio, motion = audio_score(path, step), motion_score(path, step)
    size = max(len(audio), len(motion))
    audio, motion = (np.pad(x, (0, size - len(x))) for x in (audio, motion))
    weights = (0.6, 0.4) if audio.any() and motion.any() else (1.0, 1.0)  # إشارة وحيدة تأخذ الوزن كاملاً
    score = np.clip(weights[0] * audio + weights[1] * motion + 0.10 * ((audio >= 0.68) & (motion >= 0.68)), 0, 1)
    groups = []
    for i in np.flatnonzero(score >= min_score):
        if groups and (i - groups[-1][-1]) * step <= merge_gap_sec:
            groups[-1].append(i)
        else:
            groups.append([i])
    peaks = sorted((max(g, key=lambda i: score[i]) for g in groups), key=lambda i: -score[i])[:limit]
    return [{"time": round(float(i) * step, 2), "score": round(float(score[i]), 2),
             "audio": round(float(audio[i]), 2), "motion": round(float(motion[i]), 2)} for i in sorted(peaks)]
