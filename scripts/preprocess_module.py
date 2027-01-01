# -*- coding: utf-8 -*-
"""تنظيف مقاطع .mp4 قبل الضغط والرفع: يكتب نسخة نظيفة في Clean_Ready ولا يعدّل الأصل."""
from __future__ import annotations
import functools
import json
import shutil
import subprocess
from pathlib import Path

CLEAN_DIRNAME = "Clean_Ready"
MANIFEST_NAME = "_manifest.json"
SPEED_PTS = 0.98
ZOOM = 1.03
# التكبير: نكبّر ثم نقص الوسط بأبعاد المصدر نفسها (زوجية دائماً لأن libx264 يرفض الفردية)
VIDEO_FILTER = (f"setpts={SPEED_PTS}*PTS,scale=ceil(iw*{ZOOM}/2)*2:ceil(ih*{ZOOM}/2)*2:flags=lanczos,"
                f"crop=trunc(iw/{ZOOM}/2)*2:trunc(ih/{ZOOM}/2)*2,eq=contrast=1.03:saturation=1.05")
# aresample يملأ بداية الصوت المتأخر بصمت قبل التسريع، و apad يكمل الصوت حتى نهاية الصورة
AUDIO_FILTER = f"aresample=48000:async=1:first_pts=0,atempo={1 / SPEED_PTS:.6f},apad"
# مقاطع HDR (iPhone) تتحول إلى SDR فعلي؛ بدونه يخرج ملف 8-bit معلّم HDR بألوان خاطئة
HDR_TRANSFERS = {"arib-std-b67", "smpte2084"}
TONEMAP_FILTER = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
                  "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,")
SDR_TAGS = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
# ‏-r 60 على المخرج لا كمرشح fps: المرشح بعد setpts يجمّد الإطار الأخير في نسخ ffmpeg القديمة
# جودة قصوى قبل CapCut: crf 16 + preset slow + sws_flags lanczos (كان fast/crf22 فيفقد التفاصيل قبل المونتاج)
ENCODE_ARGS = ["-r", "60", "-c:v", "libx264", "-preset", "slow", "-crf", "16",
               "-pix_fmt", "yuv420p", "-sws_flags", "lanczos"]
AUDIO_ARGS = ["-c:a", "aac", "-b:a", "128k"]
# -map_metadata -1 يوقف النسخ من المصدر، و bitexact يمنع ffmpeg من كتابة وسم إصداره في الملف
STRIP_ARGS = ["-map_metadata", "-1", "-map_chapters", "-1",
              "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact"]
SETTINGS_KEY = " ".join([VIDEO_FILTER, AUDIO_FILTER, TONEMAP_FILTER, *ENCODE_ARGS, *AUDIO_ARGS, *STRIP_ARGS])


def list_mp4s(folder: Path) -> list[Path]:
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() == ".mp4" and p.stat().st_size > 0)


def _probe(path: Path) -> dict:
    """مدة مسار الصورة نفسه (لا مدة الملف: الصوت قد يكون أطول)؛ المدة 0 إن لم يكن هناك فيديو مقروء."""
    cmd = ["ffprobe", "-v", "error", "-show_entries",
           "stream=codec_type,duration,color_transfer:stream_disposition=attached_pic:format=duration",
           "-of", "json", str(path)]
    out = {"duration": 0.0, "has_audio": False, "hdr": False}
    try:
        info = json.loads(subprocess.run(cmd, capture_output=True, check=True).stdout)
        streams = info.get("streams", [])
        out["has_audio"] = any(s.get("codec_type") == "audio" for s in streams)
        video = next(s for s in streams if s.get("codec_type") == "video"
                     and not (s.get("disposition") or {}).get("attached_pic"))
        out["duration"] = float(video.get("duration") or info["format"]["duration"])
        out["hdr"] = video.get("color_transfer") in HDR_TRANSFERS
    except (OSError, subprocess.CalledProcessError, StopIteration, KeyError, ValueError):
        pass
    return out


@functools.lru_cache(maxsize=1)
def _can_tonemap() -> bool:
    res = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, errors="ignore")
    return " zscale " in res.stdout and " tonemap " in res.stdout


def clean_video(src: Path, dst: Path) -> None:
    """ينظّف مقطعاً واحداً؛ يكتب لملف مؤقت ثم يستبدل، فلا يبقى ناتج ناقص. يرمي RuntimeError عند الفشل."""
    info = _probe(src)
    if info["duration"] <= 0:
        raise RuntimeError("الملف تالف أو بلا مسار فيديو")
    tmp = dst.with_name(dst.name + ".tmp")
    tonemap = info["hdr"] and _can_tonemap()
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:V:0",
           "-vf", (TONEMAP_FILTER if tonemap else "") + VIDEO_FILTER, *ENCODE_ARGS, *(SDR_TAGS if tonemap else [])]
    if info["has_audio"]:
        cmd += ["-map", "0:a:0", "-af", AUDIO_FILTER, *AUDIO_ARGS]
    # -t: ينتهي الصوت والصورة معاً، فلا يبقى ذيل بلا إطارات يظهر مجمّداً أو أسود في CapCut
    cmd += [*STRIP_ARGS, "-t", f"{info['duration'] * SPEED_PTS:.3f}", "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    try:
        res = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            raise RuntimeError(res.stderr.decode(errors="ignore").strip()[-200:] or "ffmpeg فشل")
        if _probe(tmp)["duration"] <= 0:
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
