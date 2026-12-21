"""
المصدر الأصلي: https://github.com/jekku0966/HighlightMiner
مستعار ومكيّف من منطق (Audio Excitement / Onset Scan) ومعاملات settings.json
الوظيفة: اكتشاف قفزات الطاقة الصوتية ودمج اللحظات المتقاربة (merge_gap_sec) بدون اعتماديات خارجية.
"""
import wave, math, struct

def extract_audio_highlights(wav_path: str, window_sec: float = 0.5, min_score: float = 1.8, merge_gap_sec: float = 2.0) -> list[dict]:
    with wave.open(wav_path, 'rb') as wf:
        rate, channels, width = wf.getframerate(), wf.getnchannels(), wf.getsampwidth()
        chunk = int(rate * window_sec)
        energies = []
        while frames := wf.readframes(chunk):
            fmt = f"<{len(frames) // width}{'h' if width == 2 else 'b'}"
            samples = struct.unpack(fmt, frames)[::channels]
            energies.append(math.sqrt(sum(s * s for s in samples) / max(len(samples), 1)))

    if not energies:
        return []

    baseline = sum(energies) / len(energies) or 1.0
    candidates = []
    for i, rms in enumerate(energies):
        score = round(rms / baseline, 2)
        if score >= min_score:
            t = round(i * window_sec, 2)
            if candidates and (t - candidates[-1]["end_sec"]) <= merge_gap_sec:
                candidates[-1]["end_sec"] = round(t + window_sec, 2)
                candidates[-1]["peak_score"] = max(candidates[-1]["peak_score"], score)
            else:
                candidates.append({"start_sec": t, "end_sec": round(t + window_sec, 2), "peak_score": score})
    return candidates
