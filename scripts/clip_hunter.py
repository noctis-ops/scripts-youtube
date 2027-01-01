# -*- coding: utf-8 -*-
"""صائد المقاطع الذكي (مستقل): يجلب مقاطع كوميدية قصيرة ويصنفها موضوعياً بصرامة
into Ranking_Project/{Topic}_Batch_NN بمعدل 5 مقاطع متجانسة لكل مجلد — جاهزة للسكربت الرئيسي.

المصادر: Reddit (مجتمعات نظيفة) + بحث YouTube Shorts عبر yt-dlp. التصنيف بالكلمات المفتاحية
من hunter_config.json (+ تحقق Gemini اختياري بـ --gemini). فلترة ffprobe (4-15 ثانية/دقة)،
ورفض المكرر ببصمة الإطارات مقابل used_hashes.json، وقصّ الصمت الميت عبر FFmpeg.
كل فشل فردي يُتجاوز (fail-soft) ولا يوقف الصيد.

الاستخدام:
    python scripts/clip_hunter.py                     # كل المواضيع في الإعدادات
    python scripts/clip_hunter.py --topics Kids_Fails,Pool_Water_Fails
    python scripts/clip_hunter.py --gemini --limit 30 # تحقق Gemini + حجم بحث أكبر
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
USED_HASHES_FILE = HERE / "used_hashes.json"
SEEN_FILE = HERE / "hunter_seen.json"
DEFAULT_CONFIG = HERE / "hunter_config.json"


def log(msg: str) -> None:
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# الإعدادات والتصنيف
# ---------------------------------------------------------------------------
def load_config(path: str = "") -> dict:
    candidates = [Path(path)] if path else [DEFAULT_CONFIG, HERE.parent / "hunter_config.json", Path("hunter_config.json")]
    for cand in candidates:
        if cand and Path(cand).is_file():
            try:
                return json.loads(Path(cand).read_text(encoding="utf-8"))
            except Exception as exc:
                log(f"  ! تعذر قراءة {cand}: {exc}")
    log("  ! لم يوجد hunter_config.json؛ تُستخدم الإعدادات الافتراضية المدمجة")
    return {"min_duration_sec": 4, "max_duration_sec": 15, "min_dimension": 640, "topics": {}}


def _kw_hit(kw: str, text: str) -> bool:
    kw = kw.casefold()
    if " " in kw:
        return kw in text
    return re.search(rf"\b{re.escape(kw)}s?\b", text) is not None


def classify(title: str, tags: list | None, topics: dict) -> tuple[str | None, dict]:
    """تصنيف صارم منعاً للخلط العشوائي: الفائز يجب أن يتقدم بفارق واضح، وإلا يُرفض المقطع."""
    blob = (" " + (title or "") + " " + " ".join(str(t) for t in (tags or []))).casefold()
    scores: dict[str, int] = {}
    for name, cfg in topics.items():
        s = 0
        for kw in cfg.get("keywords") or []:
            if _kw_hit(str(kw), blob):
                s += 2 if kw.casefold() in (title or "").casefold() else 1
        scores[name] = s
    if not scores:
        return None, scores
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    top_name, top_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if top_score >= 2 and top_score > second:
        return top_name, scores
    return None, scores


def gemini_verify(topic: str, title: str, topics: dict) -> str:
    """تحقق Gemini سريع من التصنيف الموضوعي (اختياري، fail-soft: أي فشل يبقي التصنيف)."""
    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        return topic
    try:
        from google import genai
        client = genai.Client(api_key=key)
        model = os.environ.get("HUNTER_GEMINI_MODEL") or os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        prompt = (f"Classify this funny short video title into exactly ONE topic from {sorted(topics)}, "
                  f"or answer 'none' if it fits none or several equally:\nTitle: {title}")
        resp = client.models.generate_content(model=model, contents=prompt)
        answer = (getattr(resp, "text", "") or "").strip().casefold()
        for name in topics:
            if name.casefold() == answer:
                return name
        return "none" if answer == "none" else topic
    except Exception:
        return topic


# ---------------------------------------------------------------------------
# الجلب والفحص الفني
# ---------------------------------------------------------------------------
def _cookies_file() -> str:
    """ملف كوكيز yt-dlp (cookies.txt في scripts/ أو data/) لتجاوز حظر «Sign in to confirm you're not a bot»."""
    env = os.environ.get("YTDLP_COOKIES", "").strip()
    candidates = [env] if env else []
    candidates += [str(HERE / "cookies.txt"), str(HERE.parent / "data" / "cookies.txt"),
                   str(Path.cwd() / "cookies.txt"), str(Path.cwd() / "data" / "cookies.txt")]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    return ""


def _flat(url: str, limit: int) -> list[dict]:
    import yt_dlp
    opts = {"extract_flat": True, "quiet": True, "no_warnings": True, "skip_download": True,
            "match_filter": "duration <= 18",  # شورتس فقط قبل التحميل — لا تجميعات طويلة
            "playlistend": limit or None}
    cookies = _cookies_file()
    if cookies:
        opts["cookiefile"] = cookies
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    out = []
    for e in (info or {}).get("entries") or []:
        if e and e.get("id"):
            out.append(e)
    return out


def _shorts_query(q: str) -> str:
    """استعلام بحث مقصور على الشورتس القصيرة (يضيف ‎#shorts‎ إن غابت)."""
    q = (q or "").strip()
    return q if "#shorts" in q.casefold() else f"{q} #shorts"


_REDDIT_VIDEO_HOSTS = ("v.redd.it", "streamable.com", "gfycat.com", "youtube.com", "youtu.be")


def _parse_reddit_children(children: list) -> list[dict]:
    """يحول أبناء ردود Reddit JSON إلى مرشحين بروابط قابلة لـ yt-dlp (رابط فيديو مباشر أو رابط المنشور)."""
    out = []
    for child in children or []:
        post = (child or {}).get("data") or {}
        link = str(post.get("url") or "")
        hosted = next((h for h in _REDDIT_VIDEO_HOSTS if h in link.casefold()), "")
        if not (post.get("is_video") or post.get("media") or hosted):
            continue
        if hosted:
            watch = link
        elif post.get("permalink"):
            watch = "https://www.reddit.com" + post["permalink"]
        elif link.startswith("http"):
            watch = link
        else:
            continue
        out.append({"id": post.get("name") or watch, "title": post.get("title") or "",
                    "url": watch, "tags": []})
    return out


def _reddit_candidates(sub: str, limit: int) -> list[dict]:
    """يجلب منشورات Reddit عبر JSON API مباشرة (yt-dlp يرفض روابط reddit.com بـ Unsupported URL)."""
    url = f"https://www.reddit.com/r/{sub}/top.json?t=week&limit={max(1, min(limit, 100))}"
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; clip-hunter ranking-shorts collector)"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    return _parse_reddit_children((payload.get("data") or {}).get("children") or [])


def gather_candidates(cfg_topic: dict, limit: int) -> list[dict]:
    seen: dict[str, dict] = {}
    for q in cfg_topic.get("youtube_queries") or []:
        try:
            for e in _flat(f"ytsearch{limit}:{_shorts_query(q)}", limit):
                cid = str(e.get("id"))
                seen.setdefault(cid, {"id": cid, "title": e.get("title") or "",
                                      "url": e.get("url") if str(e.get("url", "")).startswith("http")
                                              else f"https://www.youtube.com/watch?v={cid}",
                                      "tags": e.get("tags") or []})
        except Exception as exc:
            log(f"    ! بحث YouTube فشل ({q}): {type(exc).__name__}")
    for sub in cfg_topic.get("subreddits") or []:
        try:
            for cand in _reddit_candidates(sub, limit):
                seen.setdefault(cand["id"], cand)
        except Exception as exc:
            log(f"    ! مصدر Reddit فشل (r/{sub}): {type(exc).__name__}")
    return list(seen.values())


def probe(path: Path) -> tuple[float, int, int]:
    """(المدة بالثواني, العرض, الارتفاع) عبر ffprobe؛ (0,0,0) عند الفشل."""
    try:
        p = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,duration:format=duration", "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=60)
        info = json.loads(p.stdout or "{}")
        stream = (info.get("streams") or [{}])[0]
        dur = float(stream.get("duration") or info.get("format", {}).get("duration") or 0)
        return dur, int(stream.get("width") or 0), int(stream.get("height") or 0)
    except Exception:
        return 0.0, 0, 0


def _fingerprint(path: Path, dur: float) -> list[str]:
    frames: list[str] = []
    try:
        for frac in (0.08, 0.2, 0.35, 0.5, 0.65, 0.8, 0.9, 0.97):
            p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{dur * frac:.2f}", "-i", str(path),
                                "-frames:v", "1", "-vf", "scale=8:8,format=gray", "-f", "rawvideo", "-"],
                               capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            if len(p.stdout) >= 64:
                frames.append(p.stdout[:64].hex())
    except Exception:
        return []
    return frames


def _similarity(a: list[str], b: list[str]) -> float:
    sims = []
    for x, y in zip(a, b):
        try:
            ba, bb = bytes.fromhex(x), bytes.fromhex(y)
            if ba and len(ba) == len(bb):
                sims.append(1.0 - (sum(abs(u - v) for u, v in zip(ba, bb)) / len(ba)) / 255.0)
        except Exception:
            continue
    return sum(sims) / len(sims) if sims else 0.0


def _used_hash_frames() -> list[list[str]]:
    try:
        data = json.loads(USED_HASHES_FILE.read_text(encoding="utf-8"))
        return [e.get("frames") or [] for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def trim_silence(src: Path, dst: Path) -> Path:
    """قصّ الصمت الميت من الطرفين عبر silencedetect ثم إعادة ترميز؛ عند أي شك يُنسخ الأصل."""
    try:
        p = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(src), "-af", "silencedetect=noise=-45dB:d=0.25",
                            "-f", "null", "-"], capture_output=True, text=True, timeout=120)
        log_text = p.stderr or ""
        dur, _, _ = probe(src)
        silences = [(float(a), float(b)) for a, b in
                    re.findall(r"silence_start:\s*([\d.]+).*?silence_end:\s*([\d.]+)", log_text, re.S)]
        if not silences or dur <= 0:
            shutil.copyfile(src, dst)
            return dst
        speech_start = silences[0][1] if silences[0][0] < 1.5 else 0.05
        speech_end = silences[-1][0] if silences[-1][1] > dur - 1.5 else dur - 0.05
        speech_start = max(0.0, speech_start - 0.05)
        speech_end = min(dur, speech_end + 0.05)
        if speech_end - speech_start < 2.0 or (speech_start < 0.1 and speech_end > dur - 0.1):
            shutil.copyfile(src, dst)
            return dst
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{speech_start:.2f}", "-to", f"{speech_end:.2f}",
                        "-i", str(src), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", str(dst)],
                       check=True, timeout=300, stdin=subprocess.DEVNULL)
        return dst if dst.is_file() and dst.stat().st_size > 0 else src
    except Exception:
        try:
            shutil.copyfile(src, dst)
            return dst
        except Exception:
            return src


def download(url: str, tmpdir: Path) -> Path | None:
    import yt_dlp
    before = {p.name for p in tmpdir.glob("*")}
    opts = {"quiet": True, "no_warnings": True, "skip_download": False,
            # صيغة مرنة: دمج فيديو+صوت mp4 أولاً ثم أي mp4 ثم الأفضل — بلا «Requested format is not available»
            "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
            "outtmpl": str(tmpdir / "%(id)s.%(ext)s")}
    cookies = _cookies_file()
    if cookies:
        opts["cookiefile"] = cookies
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.extract_info(url, download=True)
    except Exception as exc:
        log(f"    ! تنزيل فشل: {type(exc).__name__}")
        return None
    new = [p for p in tmpdir.glob("*") if p.name not in before and p.suffix.lower() in (".mp4", ".webm", ".mkv")]
    return new[0] if new else None


# ---------------------------------------------------------------------------
# التوزيع على مجلدات المواضيع المكتملة (5 مقاطع متجانسة)
# ---------------------------------------------------------------------------
def _batch_folders(root: Path, topic: str) -> list[Path]:
    return sorted(p for p in root.glob(f"{topic}_Batch_*") if p.is_dir())


def place_clip(root: Path, topic: str, src: Path) -> Path:
    for folder in _batch_folders(root, topic):
        clips = sorted(p for p in folder.glob("*.mp4"))
        if len(clips) < 5:
            dest = folder / f"{len(clips) + 1}.mp4"
            shutil.copyfile(src, dest)
            return dest
    existing = _batch_folders(root, topic)
    nxt = len(existing) + 1
    folder = root / f"{topic}_Batch_{nxt:02d}"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "1.mp4"
    shutil.copyfile(src, dest)
    return dest


def _load_seen() -> dict:
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def find_projects_root() -> Path:
    env_dir = os.environ.get("RANKING_PROJECT_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    for base in [Path.home() / "Desktop", Path.home() / "Downloads", Path.home() / "Documents", Path.cwd()]:
        cand = base / "Ranking_Project"
        if cand.is_dir():
            return cand.resolve()
    return (Path.home() / "Desktop" / "Ranking_Project").resolve()


def main() -> None:
    ap = argparse.ArgumentParser(description="صيد مقاطع كوميدية وتصنيفها موضوعياً إلى دفعات من 5 مقاطع متجانسة")
    ap.add_argument("--config", default="", help="مسار hunter_config.json")
    ap.add_argument("--root", default="", help="مجلد Ranking_Project (الافتراضي: اكتشاف تلقائي)")
    ap.add_argument("--topics", default="", help="مواضيع مفصولة بفاصلة (الافتراضي: الكل من الإعدادات)")
    ap.add_argument("--limit", type=int, default=25, help="حجم البحث لكل مصدر (الافتراضي 25)")
    ap.add_argument("--max-downloads", type=int, default=12, help="أقصى تنزيلات لكل موضوع في التشغيل")
    ap.add_argument("--gemini", action="store_true", help="تحقق Gemini إضافي من التصنيف (يحتاج GEMINI_API_KEY)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    topics: dict = cfg.get("topics") or {}
    if args.topics:
        wanted = {t.strip() for t in args.topics.split(",") if t.strip()}
        topics = {k: v for k, v in topics.items() if k in wanted}
    if not topics:
        raise SystemExit("لا مواضيع في الإعدادات.")
    # موجز ترند الرادار (data/trend_brief.json): موضوع رائج يُقدَّم أولاً وتُضاف استعلاماته للبحث
    brief = {}
    for cand in [os.environ.get("TREND_BRIEF_PATH", ""), str(HERE.parent / "data" / "trend_brief.json"),
                 "data/trend_brief.json"]:
        if cand and Path(cand).is_file():
            try:
                brief = json.loads(Path(cand).read_text(encoding="utf-8"))
                break
            except Exception:
                brief = {}
    hot = str(brief.get("hunter_topic") or "")
    if hot and hot in topics:
        queries = [q for q in (brief.get("search_queries") or []) if q]
        existing_q = list(topics[hot].get("youtube_queries") or [])
        topics[hot]["youtube_queries"] = existing_q + [q for q in queries if q not in existing_q]
        topics = {hot: topics.pop(hot), **topics}
        log(f"🔥 موجز الترند: الموضوع الساخن الآن {hot} ({brief.get('recommended_topic', '')}) — يُصاد أولاً")
    root = Path(args.root).expanduser().resolve() if args.root else find_projects_root()
    root.mkdir(parents=True, exist_ok=True)
    min_dur = float(cfg.get("min_duration_sec", 4))
    max_dur = float(cfg.get("max_duration_sec", 15))
    min_dim = int(cfg.get("min_dimension", 640))
    seen = _load_seen()
    used_frames = _used_hash_frames()
    placed_summary: dict[str, int] = {}

    for topic, tcfg in topics.items():
        log(f"\n=== [{topic}] جمع المرشحين ===")
        candidates = gather_candidates(tcfg, args.limit)
        log(f"  مرشحون خام: {len(candidates)}")
        accepted = []
        for cand in candidates:
            if str(cand["id"]) in seen:
                continue
            low_title = cand["title"].casefold()
            if "tiktok" in low_title or "watermark" in low_title:
                continue
            hit, _scores = classify(cand["title"], cand.get("tags"), topics)
            if hit != topic:
                continue
            if args.gemini:
                hit = gemini_verify(hit, cand["title"], topics)
                if hit != topic:
                    continue
            accepted.append(cand)
        log(f"  مقبول موضوعياً لهذا المجلد فقط: {len(accepted)}")
        placed = 0
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            for cand in accepted[:args.max_downloads]:
                if placed >= 5:
                    break
                log(f"  تحميل: {cand['title'][:70]}")
                src = download(cand["url"], tmpdir)
                if src is None:
                    continue
                seen[str(cand["id"])] = topic
                dur, w, h = probe(src)
                if dur < min_dur or dur > max_dur:
                    log(f"    ! رُفض (المدة {dur:.1f}s خارج {min_dur}-{max_dur}s)")
                    continue
                if max(w, h) < min_dim:
                    log(f"    ! رُفض (الدقة {w}x{h} ضعيفة)")
                    continue
                fp = _fingerprint(src, dur)
                if fp and any(_similarity(fp, uf) >= 0.90 for uf in used_frames if uf):
                    log("    ! رُفض (مكرر ≥90% مقابل used_hashes.json)")
                    continue
                trimmed = tmpdir / f"trim_{cand['id']}.mp4"
                final = trim_silence(src, trimmed)
                dest = place_clip(root, topic, final)
                placed += 1
                placed_summary[topic] = placed_summary.get(topic, 0) + 1
                log(f"    ✓ وُضع في {dest.parent.name}/{dest.name}")
        SEEN_FILE.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")

    log("\n" + "=" * 60)
    log("تقرير المجلدات الجاهزة للمونتاج (5 مقاطع متجانسة بالضبط):")
    ready = 0
    for topic in topics:
        for folder in _batch_folders(root, topic):
            n = len(list(folder.glob("*.mp4")))
            state = "جاهز ✓" if n == 5 else f"ناقص ({n}/5)"
            if n == 5:
                ready += 1
            log(f"  {folder.name}: {state}")
    log(f"مجلدات مكتملة: {ready} | وُضع في هذا التشغيل: {placed_summary}")


if __name__ == "__main__":
    main()
