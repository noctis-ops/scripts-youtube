# -*- coding: utf-8 -*-
"""تنظيف مقاطع .mp4 قبل الضغط والرفع: يكتب نسخة نظيفة في Clean_Ready ولا يعدّل الأصل."""
from __future__ import annotations
import json
import shutil
import subprocess
from pathlib import Path

CLEAN_DIRNAME = "Clean_Ready"
MANIFEST_NAME = "_manifest.json"
VIDEO_FILTER = "setpts=0.98*PTS,scale=trunc(iw/2)*2:trunc(ih/2)*2"   # libx264 يرفض الأبعاد الفردية
AUDIO_FILTER = "atempo=1.02"
# ‏-r 60 على المخرج لا كمرشح fps: المرشح بعد setpts يجمّد الإطار الأخير في نسخ ffmpeg القديمة
ENCODE_ARGS = ["-r", "60", "-c:v", "libx264", "-preset", "fast", "-crf", "22", "-pix_fmt", "yuv420p"]
AUDIO_ARGS = ["-c:a", "aac", "-b:a", "128k"]
# -map_metadata -1 يوقف النسخ من المصدر، و bitexact يمنع ffmpeg من كتابة وسم إصداره في الملف
STRIP_ARGS = ["-map_metadata", "-1", "-map_chapters", "-1",
              "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]
SETTINGS_KEY = " ".join([VIDEO_FILTER, AUDIO_FILTER, *ENCODE_ARGS, *AUDIO_ARGS, *STRIP_ARGS])


def list_mp4s(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() == ".mp4" and p.stat().st_size > 0)


def _probe(path: Path) -> tuple[float, bool]:
    """(المدة بالثواني، هل يوجد صوت)؛ المدة 0 إن لم يكن هناك فيديو مقروء."""
    cmd = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(path)]
    try:
        info = json.loads(subprocess.run(cmd, capture_output=True, check=True).stdout)
        kinds = {s.get("codec_type") for s in info.get("streams", [])}
        return (float(info["format"]["duration"]) if "video" in kinds else 0.0), "audio" in kinds
    except (OSError, subprocess.CalledProcessError, KeyError, ValueError):
        return 0.0, False


def clean_video(src: Path, dst: Path) -> None:
    """ينظّف مقطعاً واحداً؛ يكتب لملف مؤقت ثم يستبدل، فلا يبقى ناتج ناقص. يرمي RuntimeError عند الفشل."""
    duration, has_audio = _probe(src)
    if duration <= 0:
        raise RuntimeError("الملف تالف أو بلا مسار فيديو")
    tmp = dst.with_name(dst.name + ".tmp")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:V:0", "-vf", VIDEO_FILTER, *ENCODE_ARGS]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", AUDIO_FILTER, *AUDIO_ARGS]
    cmd += [*STRIP_ARGS, "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    try:
        res = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode(errors="ignore").strip()[-200:] or "ffmpeg فشل")
        if _probe(tmp)[0] <= 0:
            raise RuntimeError("الناتج غير قابل للقراءة")
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def clean_batch(folder: Path, log=print) -> dict[Path, Path]:
    """ينظّف كل مقاطع المجلد ويعيد {المسار النظيف: المسار الأصلي}. المقطع المنظَّف سابقاً دون تغيير لا يُعاد ترميزه."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise RuntimeError("ffmpeg و ffprobe مطلوبان لتنظيف المقاطع؛ ثبّتهما وأعد فتح PowerShell")
    clean_dir = folder / CLEAN_DIRNAME
    clean_dir.mkdir(exist_ok=True)
    manifest_path = clean_dir / MANIFEST_NAME
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    sources = list_mp4s(folder)
    result: dict[Path, Path] = {}
    for i, src in enumerate(sources, start=1):
        dst = clean_dir / f"{src.stem}.mp4"
        st = src.stat()
        stamp = [st.st_size, st.st_mtime_ns, SETTINGS_KEY]
        if dst.is_file() and manifest.get(src.name) == stamp:
            log(f"  [{i}/{len(sources)}] {src.name}: منظَّف مسبقاً")
        else:
            try:
                clean_video(src, dst)
            except (OSError, RuntimeError) as exc:
                log(f"  [{i}/{len(sources)}] ! {src.name}: فشل التنظيف واستُبعد من الدفعة ({exc})")
                continue
            manifest[src.name] = stamp
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
            log(f"  [{i}/{len(sources)}] {src.name}: تم التنظيف")
        result[dst] = src
    return result
