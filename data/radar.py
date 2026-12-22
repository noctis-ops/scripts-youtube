#!/usr/bin/env python3
# radar_pro.py — رادار الشورتس العملاقة (+10M) + اكتشاف القنوات + مرجع مهارة لـ Gemini

import os
import re
import time
import json
import string
import sqlite3
import requests
import pandas as pd
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# مكتبات يوتيوب واستخراج البيانات
import yt_dlp
from googleapiclient.discovery import build

# ============ CONFIG (الإعدادات) ============
API_KEY = os.getenv("YT_API_KEY", "AIzaSyCEFDJ32kpEC1dAEG62Gzn5msClyPY6ZeU")
DB_PATH = "radar_shorts.db"

MIN_VIEWS_TARGET = 10_000_000   # الحد الأدنى 10 مليون مشاهدة
YEMEN_TZ = ZoneInfo("Asia/Aden") # توقيت اليمن (UTC+3)

SEEDS_EN = [
    "ranking funny moments", "top 5 moments", "ranking best",
    "top 5 scariest", "ranking unexpected", "top 5 craziest",
    "ranking fails", "top 5 caught on camera"
]
PREFIXES_EN = ["best", "top 5", "ranking", "funniest", "most epic"]

DISCOVERY_QUERIES = [
    "Ranking #shorts",
    "Top 5 #shorts",
    "Ranking TOP 5 #shorts",
    "Ranking funny moments #shorts",
    "Top 5 moments #shorts",
    "Tier list #shorts",
    "Best to worst #shorts"
]


# ============================================


def suggest(q, hl="en", gl="US"):
    """اقتراحات بحث يوتيوب الحقيقية"""
    try:
        r = requests.get(
            "https://suggestqueries.google.com/complete/search",
            params={"client": "firefox", "ds": "yt", "q": q, "hl": hl, "gl": gl},
            timeout=10
        )
        j = r.json()
        return j[1] if len(j) > 1 else []
    except Exception:
        return []


def harvest_keywords():
    """1) حاصد الكلمات المفتاحية (A-Z)"""
    rows = []
    for seed in SEEDS_EN:
        variants = [seed] + [f"{seed} {c}" for c in string.ascii_lowercase] + [f"{p} {seed}" for p in PREFIXES_EN]
        for v in variants:
            for s in suggest(v):
                rows.append({"keyword": s, "seed": seed, "date": datetime.now(timezone.utc).isoformat()})
            time.sleep(0.1)
        print(f"[+] تم تعدين الكلمات للجذر: {seed}")
        
    df = pd.DataFrame(rows).drop_duplicates("keyword")
    print(f"[KEYWORDS] إجمالي الكلمات الفريدة المكتشفة: {len(df)}")
    return df


def auto_discover_shorts_and_channels(queries, per_query=40):
    """2) الاكتشاف التلقائي للشورتس والقنوات العملاقة دون كتابتها يدوياً"""
    opts = {"quiet": True, "extract_flat": True, "skip_download": True, "no_warnings": True}
    discovered_videos = []
    discovered_channels = set()

    with yt_dlp.YoutubeDL(opts) as ydl:
        for q in queries:
            print(f"[*] جاري البحث التلقائي عن: {q}")
            try:
                info = ydl.extract_info(f"ytsearch{per_query}:{q}", download=False)
                for e in (info.get("entries") or []):
                    if not e:
                        continue
                    vid_id = e.get("id")
                    ch_url = e.get("channel_url") or e.get("uploader_url")
                    ch_id = e.get("channel_id")

                    if vid_id:
                        discovered_videos.append({"video_id": vid_id, "source": "auto_search"})
                    if ch_url:
                        discovered_channels.add(ch_url)
                    elif ch_id:
                        discovered_channels.add(f"https://www.youtube.com/channel/{ch_id}")
            except Exception as ex:
                print(f"[!] خطأ في البحث '{q}': {ex}")
            time.sleep(1)

    print(f"[DISCOVERY] تم اكتشاف {len(discovered_channels)} قناة و {len(discovered_videos)} فيديو أولي.")
    return discovered_videos, list(discovered_channels)


def fetch_channel_shorts(channel_url, max_videos=100):
    """3) الدخول لقسم /shorts في كل قناة مكتشفة وسحب الأرشيف"""
    shorts_url = channel_url.rstrip("/") + "/shorts"
    opts = {
        "quiet": True, "extract_flat": True, "skip_download": True,
        "playlist_end": max_videos, "no_warnings": True
    }
    out = []
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(shorts_url, download=False)
            for e in (info.get("entries") or []):
                if e and e.get("id"):
                    out.append({"video_id": e.get("id"), "source": shorts_url})
    except Exception:
        pass
    time.sleep(1)
    return out


def parse_iso_duration_seconds(dur):
    """تحويل مدة يوتيوب ISO 8601 إلى ثوانٍ للتأكد أنه Shorts"""
    if not dur:
        return 999
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur)
    if not m:
        return 999
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return h * 3600 + mins * 60 + s


def enrich_and_filter_shorts(video_ids):
    """4) جلب الإحصائيات الدقيقة + الفلترة الذكية لقنوات الترتيب (+10M) + توقيت اليمن"""
    if not video_ids:
        return pd.DataFrame()

    yt = build("youtube", "v3", developerKey=API_KEY)
    rows = []

    # قائمة استبعاد للقنوات التي ليست قنوات تجميع/ترتيب (مثل القنوات الطبية/الرياضية)
    EXCLUDED_CHANNELS = ["squat university", "medical", "doctor", "fitness"]

    for i in range(0, len(video_ids), 50):
        chunk = video_ids[i:i + 50]
        try:
            res = yt.videos().list(part="statistics,contentDetails,snippet", id=",".join(chunk)).execute()
            for v in res.get("items", []):
                sn = v["snippet"]
                st = v.get("statistics", {})
                cd = v["contentDetails"]

                duration_sec = parse_iso_duration_seconds(cd.get("duration"))
                views = int(st.get("viewCount", 0))
                channel_name = sn.get("channelTitle", "").lower()

                # استبعاد القنوات غير المتخصصة في التجميع
                if any(ex in channel_name for ex in EXCLUDED_CHANNELS):
                    continue

                # قبول أي فيديو شورتس تخطى 10 مليون مشاهدة من القنوات المكتشفة
                if duration_sec <= 62 and views >= MIN_VIEWS_TARGET:
                    pub_utc = datetime.fromisoformat(sn["publishedAt"].replace("Z", "+00:00"))
                    pub_yemen = pub_utc.astimezone(YEMEN_TZ)

                    rows.append({
                        "video_id": v["id"],
                        "url": f"https://youtube.com{v['id']}",
                        "title": sn.get("title", ""),
                        "channel_title": sn.get("channelTitle", ""),
                        "channel_id": sn.get("channelId", ""),
                        "views": views,
                        "likes": int(st.get("likeCount", 0)),
                        "comments": int(st.get("commentCount", 0)),
                        "duration_sec": duration_sec,
                        "published_utc": pub_utc.isoformat(),
                        "published_yemen": pub_yemen.strftime("%Y-%m-%d %H:%M:%S"),
                        "yemen_hour": pub_yemen.hour,
                        "description": sn.get("description", ""),
                        "tags": sn.get("tags", [])
                    })
        except Exception as ex:
            print(f"[!] خطأ أثناء جلب تفاصيل الفيديوهات من API: {ex}")

    return pd.DataFrame(rows)



def compute_metrics_and_skill_reference(df_vid, df_kw):
    """5) حساب مؤشرات التفوق وبناء المرجع الرسمي لـ Gemini"""
    if df_vid.empty:
        print("[!] لم يتم العثور على فيديوهات تطابق شرط +10M في هذه الجولة.")
        return df_vid

    df_vid = df_vid.drop_duplicates("video_id").copy()
    df_vid["engagement_rate"] = ((df_vid["likes"] + df_vid["comments"]) / df_vid["views"].clip(lower=1) * 100).round(2)
    df_vid["channel_median"] = df_vid.groupby("channel_title")["views"].transform("median")
    df_vid["outlier_score"] = (df_vid["views"] / df_vid["channel_median"].clip(lower=1)).round(2)
    df_vid = df_vid.sort_values("views", ascending=False)

    # حساب أفضل 3 ساعات نشر بتوقيت اليمن
    hour_counts = df_vid["yemen_hour"].value_counts().to_dict()
    best_3_hours = [f"{int(h):02d}:00" for h in list(hour_counts.keys())[:3]]

    # بناء ملف JSON لـ Gemini
    skill_reference = {
        "meta": {
            "purpose": "Official AI Skill Reference for Viral Ranking / Top 5 YouTube Shorts",
            "min_views_threshold": MIN_VIEWS_TARGET,
            "total_mega_shorts_found": int(len(df_vid)),
            "max_views_recorded": int(df_vid["views"].max()),
            "timezone": "Asia/Aden (UTC+3)",
            "generated_at_yemen": datetime.now(YEMEN_TZ).isoformat()
        },
        "publishing_schedule_yemen": {
            "best_3_hours_aden": best_3_hours,
            "hourly_distribution": {f"{int(k):02d}:00": int(v) for k, v in sorted(hour_counts.items())}
        },
        "top_discovered_channels": df_vid["channel_title"].value_counts().head(15).to_dict(),
        "top_searched_keywords": df_kw["keyword"].head(50).tolist() if (df_kw is not None and not df_kw.empty) else [],
        "viral_shorts_reference_dataset": df_vid[[
            "title", "url", "channel_title", "views", "likes", "comments",
            "engagement_rate", "outlier_score", "published_yemen", "yemen_hour", "description", "tags"
        ]].head(50).to_dict(orient="records")
    }

    with open("gemini_skill_reference.json", "w", encoding="utf-8") as f:
        json.dump(skill_reference, f, ensure_ascii=False, indent=2)

    # بناء دليل Markdown
    md_lines = [
        "# 🎯 Official Skill Reference: Viral Ranking & Top 5 Shorts (+10M Views)",
        f"- **Generated (Yemen Time):** `{skill_reference['meta']['generated_at_yemen']}`",
        f"- **Total Mega Shorts Analyzed (+10M):** `{skill_reference['meta']['total_mega_shorts_found']}`",
        f"- **Highest Views Found:** `{skill_reference['meta']['max_views_recorded']:,}` views",
        "",
        "## 🕒 Best Publishing Hours (Yemen Time - Asia/Aden)",
        *[f"- **{h}** ({hour_counts.get(int(h.split(':')[0]), 0)} viral videos)" for h in best_3_hours],
        "",
        "## 🏆 Top Performing Titles & Metrics (Learn Patterns From Here)"
    ]
    for _, row in df_vid.head(20).iterrows():
        md_lines.append(
            f"- **{row['title']}** | Views: `{row['views']:,}` | Engagement: `{row['engagement_rate']}%` | Published (Yemen): `{row['published_yemen']}` | Channel: `{row['channel_title']}`"
        )

    with open("gemini_skill_guide.md", "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))

    print("[SUCCESS] تم توليد المرجع الرسمي لـ Gemini: gemini_skill_reference.json + gemini_skill_guide.md")
    return df_vid


def main():
    print("🚀 بدء تشغيل رادار الشورتس العملاقة (+10M)...")
    df_kw = harvest_keywords()

    # 1. اكتشاف أولي عبر البحث
    search_vids, channels = auto_discover_shorts_and_channels(DISCOVERY_QUERIES, per_query=35)

    # 2. الدخول لقسم /shorts في أول 15 قناة مكتشفة لسحب أرشيفها
    all_vids = list(search_vids)
    for ch in channels[:15]:
        print(f"[*] فحص قسم /shorts في القناة: {ch}")
        all_vids.extend(fetch_channel_shorts(ch, max_videos=60))

    unique_ids = list({v["video_id"] for v in all_vids if v.get("video_id")})
    print(f"[*] إجمالي الفيديوهات الفريدة المرشحة للفحص: {len(unique_ids)}")

    # 3. جلب الإحصائيات وفلترة (+10M) وتحويل التوقيت لليمن
    df_vid = enrich_and_filter_shorts(unique_ids)

    # 4. حساب المؤشرات وتوليد مرجع المهارة لـ Gemini
    df_final = compute_metrics_and_skill_reference(df_vid, df_kw)

    # 5. حفظ البيانات في SQLite و CSV
    con = sqlite3.connect(DB_PATH)
    try:
        if not df_final.empty:
            df_export = df_final.copy()
            df_export["tags"] = df_export["tags"].apply(lambda x: "|".join(x) if isinstance(x, list) else "")
            df_export.to_sql("mega_shorts", con, if_exists="replace", index=False)
            df_export.to_csv("mega_shorts_latest.csv", index=False)
            print("[+] تم حفظ بيانات الفيديوهات في SQLite و CSV بنجاح.")

        if df_kw is not None and not df_kw.empty:
            df_kw.to_sql("keywords", con, if_exists="replace", index=False)
            print("[+] تم حفظ الكلمات المفتاحية في قاعدة البيانات.")
    finally:
        con.close()

    print("✅ اكتملت العملية بنجاح!")


if __name__ == "__main__":
    main()