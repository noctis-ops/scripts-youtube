# -*- coding: utf-8 -*-
"""فحص تقني لفيديو جاهز للنشر. يعمل وحده:  python scripts/export_check.py "C:\\...\\Video_13Part1_EN.mp4"

يكشف العيوب التي يصنعها التصدير نفسه (تجميد، سواد، صوت مفقود، HDR، عدم تطابق المدد). لا يستطيع
كشف مطالبات Content ID أو قرارات التوزيع؛ هذه تظهر في YouTube Studio فقط.
"""
from __future__ import annotations
import json
import re
import subprocess
import sys
from fractions import Fraction
from pathlib import Path

FREEZE_SEC, BLACK_SEC = 1.0, 0.6


def _filter_log(path: Path, args: list[str]) -> str:
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), *args, "-f", "null", "-"],
                          capture_output=True, text=True, errors="ignore", stdin=subprocess.DEVNULL).stderr


def _fps(value: str) -> float:
    try:
        return float(Fraction(value))
    except (ValueError, ZeroDivisionError):
        return 0.0


def inspect_video(path: Path) -> tuple[str, list[str]]:
    """(سطر المواصفات، قائمة المشاكل)."""
    res = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                         capture_output=True)
    try:
        info = json.loads(res.stdout)
        video = next(s for s in info["streams"] if s["codec_type"] == "video")
    except (ValueError, KeyError, StopIteration):
        return "", ["الملف غير مقروء أو بلا مسار فيديو"]
    audio = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    v_sec = float(video.get("duration") or info["format"].get("duration") or 0)
    w, h = int(video["width"]), int(video["height"])
    fps, nominal = _fps(video.get("avg_frame_rate", "0")), _fps(video.get("r_frame_rate", "0"))
    issues = []
    if video["codec_name"] not in ("h264", "hevc"):
        issues.append(f"ترميز {video['codec_name']}؛ الأسلم H.264")
    if video.get("pix_fmt") != "yuv420p":
        issues.append(f"صيغة ألوان {video.get('pix_fmt')} بدل yuv420p")
    if video.get("color_transfer") in ("arib-std-b67", "smpte2084"):
        issues.append("الفيديو HDR؛ أوقف HDR في إعدادات تصدير CapCut")
    if w >= h:
        issues.append(f"الأبعاد {w}x{h} ليست عمودية، فلن يُصنَّف Short")
    if v_sec > 180:
        issues.append(f"المدة {v_sec:.0f}s أطول من 3 دقائق، فلن يُصنَّف Short")
    elif v_sec > 60:
        issues.append(f"المدة {v_sec:.0f}s فوق الدقيقة: قد تُحجب عالمياً إن وُجدت عليها مطالبة Content ID")
    if abs(fps - nominal) > 0.5:
        issues.append(f"معدل إطارات متغير ({fps:.2f} مقابل {nominal:.2f})")
    loudness = "بلا صوت"
    if audio is None:
        issues.append("لا يوجد مسار صوت")
    else:
        a_sec = float(audio.get("duration") or v_sec)
        if abs(a_sec - v_sec) > 0.3:
            issues.append(f"الصوت {a_sec:.2f}s والصورة {v_sec:.2f}s غير متطابقين")
        summary = _filter_log(path, ["-vn", "-af", "ebur128=peak=true"]).rpartition("Summary:")[2]
        found = [re.search(p, summary) for p in (r"I:\s*(-?[\d.]+) LUFS", r"Peak:\s*(-?[\d.]+) dBFS")]
        lufs, peak = (float(m.group(1)) if m else -70.0 for m in found)
        loudness = f"{lufs:.1f} LUFS، ذروة {peak:.1f} dBFS"
        if lufs < -30:
            issues.append(f"الصوت شبه صامت ({lufs:.1f} LUFS)")
        elif lufs < -20:
            issues.append(f"الصوت منخفض ({lufs:.1f} LUFS؛ المعتاد قرب -14)")
        if peak > 0:
            issues.append(f"الصوت يتجاوز الحد ويتشوّه ({peak:+.1f} dBFS)")
    log = _filter_log(path, ["-an", "-vf", f"scale=270:-2,freezedetect=n=-60dB:d={FREEZE_SEC},"
                                           f"blackdetect=d={BLACK_SEC}:pix_th=0.05"])
    for start, dur in zip(re.findall(r"freeze_start: ([\d.]+)", log),
                          re.findall(r"freeze_duration: ([\d.]+)", log) + ["حتى النهاية"]):
        issues.append(f"صورة مجمّدة عند {float(start):.1f}s (المدة: {dur})")
    for start, dur in re.findall(r"black_start:([\d.]+).*?black_duration:([\d.]+)", log):
        issues.append(f"شاشة سوداء عند {float(start):.1f}s لمدة {float(dur):.1f}s")
    return f"{w}x{h}، {fps:.2f}fps، {video['codec_name']}، {v_sec:.1f}s، {loudness}", issues


def report(path: Path, log=print) -> bool:
    spec, issues = inspect_video(path)
    log(f"    [فحص] {path.name}: {spec}")
    for issue in issues:
        log(f"      ! {issue}")
    if not issues:
        log("      لا عيوب تقنية في الملف.")
    return not issues


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        sys.exit('الاستخدام: python scripts/export_check.py "مسار الفيديو.mp4" [فيديو آخر ...]')
    sys.exit(0 if all([report(Path(a)) for a in sys.argv[1:]]) else 1)
