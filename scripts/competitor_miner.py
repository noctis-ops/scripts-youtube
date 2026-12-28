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
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = REPO_ROOT / "data" / "master_analysis.json"


def _videos_url(url: str) -> str:
    """يحوّل رابط قناة إلى صفحة فيديوهاتها إن لم يكن كذلك أصلاً."""
    u = url.strip()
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


def main() -> None:
    ap = argparse.ArgumentParser(description="استخراج الفيديوهات الفيروسية لمنافس Ranking وإضافتها إلى master_analysis.json")
    ap.add_argument("url", nargs="?", default="", help="رابط قناة يوتيوب (يُطلب تفاعلياً إن غاب)")
    ap.add_argument("--min-outlier", type=float, default=3.0, help="حد مضاعف التفوق الأدنى (الافتراضي 3.0)")
    ap.add_argument("--limit", type=int, default=0, help="أقصى عدد فيديوهات يُسحب (0 = الكل)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="مسار ملف master_analysis.json")
    ap.add_argument("--no-enrich", action="store_true", help="تخطي جلب التفاصيل الكاملة للفيروسية")
    args = ap.parse_args()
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
