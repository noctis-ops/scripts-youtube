# -*- coding: utf-8 -*-
"""أداة تحليل المنافسين عند الطلب (مستقلة، بلا مفتاح YouTube API) عبر yt-dlp و pandas.

تسحب فيديوهات أي قناة منافسة في Ranking Shorts، تحسب وسيط المشاهدات ومضاعف التفوق
(outlier_score = view_count / median)، وتضيف العناوين الفيروسية الحقيقية فقط
(outlier_score >= 3.0) إلى data/master_analysis.json بنفس مخطط الملف الحالي.

الاستخدام:
    python scripts/competitor_miner.py https://www.youtube.com/@SomeRankingChannel
    python scripts/competitor_miner.py            # يطلب الرابط تفاعلياً
    python scripts/competitor_miner.py <url> --limit 100 --min-outlier 3.0
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

# مسارات إخراج نظام الترند (رادار المنافسين) — يقرأها clip_hunter.py كمدخل مواضيع جاهز
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
TREND_BRIEF_FILE = DATA_DIR / "trend_brief.json"

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "data" / "master_analysis.json"


def _clean_channel_url(url: str) -> str:
    """ينظف رابط قناة ملصق من المتصفح: يزيل معاملات التتبع (?si=…) والشظايا والشرطة الزائدة، ويوحّد النطاق."""
    u = (url or "").strip().strip("`'\"")
    u = u.split("?")[0].split("#")[0].strip().rstrip("/")
    if not u:
        return u
    if u.startswith("@"):
        return f"https://www.youtube.com/{u}"
    if u.startswith(("www.", "youtube.com", "m.youtube.com")):
        return "https://" + u
    if u.startswith(("http://", "https://")):
        return u
    if "/" in u or "." in u:
        return "https://www.youtube.com/" + u.lstrip("/")
    return u  # معرّف UC… خام


def _videos_url(url: str) -> str:
    """يحوّل رابط قناة (بعد تنظيفه) إلى صفحة فيديوهاتها إن لم يكن كذلك أصلاً."""
    u = _clean_channel_url(url)
    if u.startswith("UC") and "/" not in u and len(u) >= 20:
        return f"https://www.youtube.com/channel/{u}/videos"
    if u.endswith("/shorts"):
        return u[: -len("/shorts")] + "/videos"
    if "/videos" not in u and any(s in u for s in ("/channel/", "/@", "/c/", "/user/")):
        u = u.rstrip("/") + "/videos"
    return u


def select_viral(rows: list[dict], min_outlier: float = 3.0):
    """(وسيط المشاهدات, الصفوف الفيروسية مرتبة تنازلياً بالمشاهدات) — نقية وقابلة للاختبار دون شبكة."""
    views = [r["view_count"] for r in rows if r.get("view_count")]
    if not views:
        return 0, []
    median = statistics.median(views)
    viral = []
    for r in rows:
        if median and r.get("view_count"):
            item = dict(r)
            item["outlier_score"] = round(r["view_count"] / median, 2)
            if item["outlier_score"] >= min_outlier:
                viral.append(item)
    return median, sorted(viral, key=lambda x: -x["view_count"])


def _yemen_time(ts) -> str:
    try:
        return (datetime.fromtimestamp(int(ts), tz=timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return ""


def fetch_flat(url: str, limit: int = 0) -> list[dict]:
    """سحب مسطح (بدون تنزيل) لبيانات فيديوهات القناة عبر yt-dlp."""
    import yt_dlp
    opts = {"extract_flat": True, "quiet": True, "no_warnings": True, "skip_download": True}
    _ck = _cookies_file()
    if _ck:
        opts["cookiefile"] = _ck
    if limit:
        opts["playlistend"] = limit
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(_videos_url(url), download=False)
    rows = []
    for e in (info or {}).get("entries") or []:
        if not e or not e.get("id"):
            continue
        rows.append({
            "channel_name": e.get("uploader") or e.get("channel") or "",
            "channel_followers": e.get("channel_follower_count"),
            "channel_id": e.get("channel_id") or (info or {}).get("channel_id") or "",
            "video_id": e["id"],
            "video_url": e.get("url") if str(e.get("url", "")).startswith("http")
                         else f"https://www.youtube.com/watch?v={e['id']}",
            "title": e.get("title") or "",
            "duration": e.get("duration"),
            "view_count": e.get("view_count") or 0,
            "like_count": e.get("like_count"),
            "comment_count": e.get("comment_count"),
            "description": e.get("description") or "",
            "tags": e.get("tags") or [],
            "timestamp": e.get("timestamp"),
        })
    return rows


def enrich(rows: list[dict], max_full: int = 25) -> None:
    """يجلب التفاصيل الكاملة (وصف/وسوم/إعجاب/تعليقات) للفيروسية فقط، بحد أقصى لوقت التشغيل."""
    if not rows:
        return
    import yt_dlp
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "getcomments": False}
    _ck = _cookies_file()
    if _ck:
        opts["cookiefile"] = _ck
    with yt_dlp.YoutubeDL(opts) as ydl:
        for r in rows[:max_full]:
            try:
                full = ydl.extract_info(r["video_url"], download=False)
            except Exception:
                continue
            if not full:
                continue
            r["description"] = full.get("description") or r["description"]
            r["tags"] = full.get("tags") or r["tags"]
            r["like_count"] = full.get("like_count") or r["like_count"]
            r["comment_count"] = full.get("comment_count") or r["comment_count"]
            r["view_count"] = full.get("view_count") or r["view_count"]


def save_to_master(rows: list[dict], out_path: Path) -> int:
    """يدمج الصفوف في competitors بالمخطط الحالي للملف (بلا تكرار بالمعرّف) ويعيد عدد المضاف."""
    data: dict = {}
    if out_path.is_file():
        try:
            data = json.loads(out_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    comps = data.setdefault("competitors", {})
    by_channel: dict[str, list[dict]] = {}
    for r in rows:
        by_channel.setdefault(r.get("channel_id") or r.get("channel_name") or "unknown", []).append(r)
    added = 0
    for ch_id, items in by_channel.items():
        existing = comps.get(ch_id) or []
        seen = {v.get("video_id") for v in existing if isinstance(v, dict)}
        for r in items:
            if r["video_id"] in seen:
                continue
            existing.append({
                "channel_name": r.get("channel_name") or "",
                "channel_followers": r.get("channel_followers"),
                "video_id": r["video_id"],
                "video_url": r["video_url"],
                "title": r["title"],
                "description": r.get("description") or "",
                "tags": r.get("tags") or [],
                "duration": r.get("duration"),
                "view_count": r.get("view_count") or 0,
                "like_count": r.get("like_count"),
                "comment_count": r.get("comment_count"),
                "yemen_time": _yemen_time(r.get("timestamp")),
            })
            added += 1
        comps[ch_id] = existing
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return added


# ---------------------------------------------------------------------------
# رادار الترند اللحظي (Viral Velocity) — وضع مستقل لا يمس وضع المنقّب الأصلي
# ---------------------------------------------------------------------------
def _cookies_file() -> str:
    """ملف كوكيز yt-dlp (cookies.txt في scripts/ أو data/) لتجاوز حظر «Sign in to confirm you're not a bot»."""
    env = os.environ.get("YTDLP_COOKIES", "").strip()
    candidates = [env] if env else []
    here = Path(__file__).resolve().parent
    candidates += [str(here / "cookies.txt"), str(REPO_ROOT / "data" / "cookies.txt"),
                   str(Path.cwd() / "cookies.txt"), str(Path.cwd() / "data" / "cookies.txt")]
    for cand in candidates:
        if cand and Path(cand).is_file():
            return cand
    return ""


def _shorts_url(url: str) -> str:
    """يحوّل رابط قناة ملصق (أو معرف UC… أو @handle) بعد تنظيفه إلى رابط تبويب Shorts."""
    u = _clean_channel_url(url)
    if not u:
        return ""
    if u.startswith("UC") and "/" not in u and len(u) >= 20:
        return f"https://www.youtube.com/channel/{u}/shorts"
    if u.endswith("/shorts"):
        return u
    if u.endswith("/videos"):
        return u[: -len("/videos")] + "/shorts"
    return u.rstrip("/") + "/shorts"


def radar_fetch(channel_url: str, n: int = 30) -> list[dict]:
    """أحدث n فيديو Shorts من القناة دون تنزيل (yt-dlp flat) مع حلّ الطابع الزمني عند غيابه."""
    import yt_dlp
    target = _shorts_url(channel_url)
    rows: list[dict] = []
    opts = {"extract_flat": True, "quiet": True, "no_warnings": True, "skip_download": True,
            "playlist_items": f"1:{n}"}
    _ck = _cookies_file()
    if _ck:
        opts["cookiefile"] = _ck
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
    for e in (info or {}).get("entries") or []:
        if not e or not e.get("id"):
            continue
        rows.append({
            "channel_name": e.get("uploader") or e.get("channel") or "",
            "video_id": e["id"],
            "video_url": f"https://www.youtube.com/shorts/{e['id']}",
            "title": e.get("title") or "",
            "duration": e.get("duration"),
            "view_count": e.get("view_count") or 0,
            "timestamp": e.get("timestamp"),
        })
    missing = [r for r in rows if not r.get("timestamp")]
    if missing:
        try:
            _fopts = {"quiet": True, "no_warnings": True, "skip_download": True}
            if _ck:
                _fopts["cookiefile"] = _ck
            with yt_dlp.YoutubeDL(_fopts) as ydl:
                for r in missing[:n]:
                    try:
                        full = ydl.extract_info(r["video_url"], download=False)
                        r["timestamp"] = (full or {}).get("timestamp")
                        r["view_count"] = (full or {}).get("view_count") or r["view_count"]
                    except Exception:
                        continue
        except Exception:
            pass
    return rows


def viral_velocity(rows: list[dict], window_hours: float = 48, now_ts: float | None = None) -> list[dict]:
    """تصنيف الانفجارات اللحظية: velocity = المشاهدات / العمر بالساعات (الحد الأدنى ساعة واحدة). نقية."""
    import time
    now = now_ts if now_ts is not None else time.time()
    scored = []
    for r in rows:
        ts = r.get("timestamp")
        if not ts:
            continue
        age_h = (now - float(ts)) / 3600.0
        if age_h < 0 or age_h > window_hours:
            continue
        views = int(r.get("view_count") or 0)
        item = dict(r)
        item["age_hours"] = round(max(age_h, 0.0), 2)
        item["velocity"] = round(views / max(age_h, 1.0))
        scored.append(item)
    return sorted(scored, key=lambda x: -x["velocity"])


def _hunter_topic_match(text: str) -> str:
    """أقرب موضوع في hunter_config.json لنص الترند المقترح (مطابقة كلمات مفتاحية، fail-soft)."""
    try:
        cfg_path = Path(__file__).resolve().parent / "hunter_config.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        blob = (text or "").casefold()
        best, best_score = "", 0
        for name, tcfg in (cfg.get("topics") or {}).items():
            s = sum(1 for kw in (tcfg.get("keywords") or []) if str(kw).casefold() in blob)
            if s > best_score:
                best, best_score = name, s
        return best
    except Exception:
        return ""


def recommend_topic_gemini(top: list[dict]) -> dict:
    """يطلب من Gemini اقتراح الموضوع الرائج من أعلى 10 عناوين بالسرعة. fail-soft عند أي فشل."""
    out = {"recommended_topic": "", "why": "", "search_queries": []}
    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key or not top:
        return out
    try:
        from google import genai
        client = genai.Client(api_key=key)
        model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        listing = "\n".join(
            f"{i + 1}. ({r['velocity']:,}/h, {r['age_hours']}h) {r['title']}" for i, r in enumerate(top))
        prompt = (
            "These are the fastest-exploding YouTube Shorts titles in the funny ranking niche right now "
            "(velocity = views per hour, age in hours):\n" + listing + "\n\n"
            "Recommend the single trending TOPIC a funny-ranking Shorts channel should hunt clips for THIS WEEK. "
            "Reply ONLY with JSON: {\"topic\": \"<2-4 word topic>\", \"why\": \"<one short line>\", "
            "\"search_queries\": [\"<a YouTube Shorts search query>\", \"<another>\"]}"
        )
        resp = client.models.generate_content(model=model, contents=prompt)
        text = (getattr(resp, "text", "") or "").strip()
        start, end = text.find("{"), text.rfind("}")
        data = json.loads(text[start:end + 1]) if start >= 0 and end > start else {}
        out["recommended_topic"] = str(data.get("topic") or "").strip()
        out["why"] = str(data.get("why") or "").strip()
        out["search_queries"] = [str(q) for q in (data.get("search_queries") or []) if str(q).strip()][:3]
    except Exception:
        pass
    return out


def run_radar(channel_urls: list[str], window_hours: float = 48, top_n: int = 10) -> dict:
    """يسحب أحدث Shorts من قنوات المنافسين، يحسب Viral Velocity، ويحفظ موجز الترند JSON."""
    import time
    rows: list[dict] = []
    for ch in channel_urls:
        try:
            rows.extend(radar_fetch(ch, 30))
        except Exception as exc:
            print(f"  ! الرادار: فشل سحب {ch}: {type(exc).__name__}")
    ranked = viral_velocity(rows, window_hours)[:top_n]
    rec = recommend_topic_gemini(ranked)
    hunter_topic = _hunter_topic_match(rec["recommended_topic"]) if rec["recommended_topic"] else ""
    if not hunter_topic and ranked:
        hunter_topic = _hunter_topic_match(ranked[0]["title"])
    brief = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "window_hours": window_hours,
        "scanned": len(rows),
        "channels": channel_urls,
        "top": [{"title": r["title"], "video_url": r["video_url"], "view_count": r["view_count"],
                 "age_hours": r["age_hours"], "velocity": r["velocity"],
                 "channel_name": r.get("channel_name", "")} for r in ranked],
        "recommended_topic": rec["recommended_topic"],
        "hunter_topic": hunter_topic,
        "search_queries": rec["search_queries"],
        "why": rec["why"],
    }
    TREND_BRIEF_FILE.parent.mkdir(parents=True, exist_ok=True)
    TREND_BRIEF_FILE.write_text(json.dumps(brief, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nرادار الترند: مُسح {brief['scanned']} فيديو | نافذة {window_hours} ساعة")
    for i, r in enumerate(ranked, 1):
        print(f"  {i}. {r['velocity']:>10,}/h  ({r['age_hours']}h)  {r['title']}")
    if brief["recommended_topic"]:
        print(f"\nالموضوع الرائج المقترح: {brief['recommended_topic']}"
              + (f"  ← موضوع الصائد: {hunter_topic}" if hunter_topic else ""))
    print(f"حُفظ موجز الترند في {TREND_BRIEF_FILE}")
    return brief


def _competitor_channel_urls() -> list[str]:
    """قنوات المنافسين المعروفة من master_analysis.json (معرفات UC…) عند غياب روابط يدوية."""
    try:
        data = json.loads(DEFAULT_OUT.read_text(encoding="utf-8"))
        ids = list((data.get("competitors") or {}).keys())
        return [f"https://www.youtube.com/channel/{cid}" for cid in ids]
    except Exception:
        return []


def main() -> None:
    ap = argparse.ArgumentParser(description="استخراج الفيديوهات الفيروسية لمنافس Ranking وإضافتها إلى master_analysis.json")
    ap.add_argument("url", nargs="?", default="", help="رابط قناة يوتيوب (يُطلب تفاعلياً إن غاب)")
    ap.add_argument("--min-outlier", type=float, default=3.0, help="حد مضاعف التفوق الأدنى (الافتراضي 3.0)")
    ap.add_argument("--limit", type=int, default=0, help="أقصى عدد فيديوهات يُسحب (0 = الكل)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="مسار ملف master_analysis.json")
    ap.add_argument("--no-enrich", action="store_true", help="تخطي جلب التفاصيل الكاملة للفيروسية")
    ap.add_argument("--radar", action="store_true",
                    help="وضع رادار الترند: أحدث 30 Shorts من أكبر المنافسين + Viral Velocity + توصية Gemini")
    ap.add_argument("--radar-hours", type=float, default=48, help="نافذة الرادار بالساعات (الافتراضي 48)")
    args = ap.parse_args()
    if args.radar:
        channels = [u.strip() for u in args.url.split(",") if u.strip()] or _competitor_channel_urls()
        if not channels:
            raise SystemExit("لا قنوات للرادار: مرّر رابط قناة أو أضف منافسين إلى master_analysis.json")
        run_radar(channels, window_hours=args.radar_hours)
        return
    url = args.url.strip() or input("الصق رابط قناة المنافس: ").strip()
    if not url:
        raise SystemExit("لم يُدخل رابط.")
    try:
        import pandas as pd
    except ImportError:
        raise SystemExit("pandas/yt-dlp غير مثبتين: pip install pandas yt-dlp")
    rows = fetch_flat(url, args.limit)
    if not rows:
        raise SystemExit("لم تُوجد فيديوهات في الرابط المدخل.")
    df = pd.DataFrame(rows)
    median, viral = select_viral(rows, args.min_outlier)
    print(f"\nالقناة: {rows[0].get('channel_name', '')}")
    print(f"فيديوهات مُحللة: {len(df)} | وسيط المشاهدات (pandas): {df['view_count'].median():,.0f} "
          f"| فيروسية (≥{args.min_outlier}x): {len(viral)}")
    for r in viral:
        print(f"  {r['view_count']:>12,} ({r['outlier_score']}x)  {r['title']}")
    if not args.no_enrich:
        enrich(viral)
    added = save_to_master(viral, Path(args.out))
    print(f"\nأُضيف {added} عنواناً فيروسياً جديداً إلى {args.out}")


if __name__ == "__main__":
    main()
