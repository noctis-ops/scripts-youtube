# -*- coding: utf-8 -*-
"""عقل التحليلات (مستقل): يتعلم من أداء فيديوهات القناة الحقيقي ويكتب learned_rules.json
التي يقرأها السكربت الرئيسي تلقائياً (fail-soft) عند كتابة الدفعات التالية.

المصادر:
  1) YouTube Analytics API عبر حساب خدمة (اختياري، --api): views, averageViewPercentage,
     shares, subscribersGained لكل فيديو منشور.
  2) ملفات YouTube Studio CSV في data/ (الافتراضي): أعمدة مثل Views / Average percentage
     viewed / Viewed vs Swiped Away / Shares / Subscribers gained.
السياق الإبداعي (عناوين/هوكات/معايير) يُدمج من recent_scripts.json إن وُجد.
ثم تُرسل النجاحات والفشل إلى Gemini لاستنتاج قواعد احتفاظ عملية قصيرة تُحفظ في learned_rules.json.

الاستخدام:
    python scripts/analytics_brain.py                 # أحدث CSV في data/
    python scripts/analytics_brain.py --csv data/studio_export.csv
    python scripts/analytics_brain.py --api --days 90 # حساب خدمة: YT_ANALYTICS_CREDENTIALS + YT_CHANNEL_ID
GEMINI_API_KEY يُقرأ تلقائياً من scripts/.env (نفس آلية ranking_titler.py) — لا حاجة لتعريفه يدوياً.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
DEFAULT_OUT = HERE / "learned_rules.json"
CONTEXT_CANDIDATES = [HERE / "recent_scripts.json", REPO_ROOT / "data" / "recent_scripts.json"]


def log(msg: str) -> None:
    print(msg, flush=True)


def load_dotenv_file(paths: list | None = None) -> None:
    """يقرأ .env تلقائياً بنفس آلية ranking_titler.load_dotenv_file (setdefault: لا يطغى على البيئة الحقيقية).
    الافتراضي: scripts/.env ثم جذر المستودع .env — فيكفي تعريف GEMINI_API_KEY مرة واحدة ليعملا معاً."""
    candidates = paths or [HERE / ".env", REPO_ROOT / ".env"]
    for env_path in candidates:
        try:
            env_path = Path(env_path)
            if not env_path.is_file():
                continue
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
        except Exception:
            continue


# ---------------------------------------------------------------------------
# تحليل CSV الاستوديو (متسامح مع أسماء الأعمدة وترجماتها)
# ---------------------------------------------------------------------------
def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "").replace("%", "").replace("+", "").replace("−", "-")
    if not s:
        return None
    m = re.match(r"-?\d+(?:\.\d+)?", s)
    try:
        return float(m.group(0)) if m else None
    except Exception:
        return None


def _colmap(headers: list[str]) -> dict[str, int]:
    """خريطة الحقول إلى فهارس الأعمدة بمطابقة جزئية غير حساسة لحالة الأحرف."""
    wanted = {
        "title": ("title", "video", "العنوان", "الفيديو"),
        "views": ("views", "المشاهدات"),
        "avg_pct": ("average percentage viewed", "avg view percentage", "averageviewpercentage"),
        "viewed_pct": ("viewed (%)", "viewed %", "viewed"),
        "swiped_pct": ("swiped",),
        "shares": ("shares", "المشاركات"),
        "subs": ("subscribers gained", "subscribers", "المشتركون"),
    }
    out: dict[str, int] = {}
    for i, h in enumerate(headers):
        hl = (h or "").strip().casefold()
        for key, needles in wanted.items():
            if key in out:
                continue
            if key == "viewed_pct" and "swiped" in hl:
                continue
            if key == "title" and ("views" in hl or "مشاهد" in hl):
                continue
            if any(n in hl for n in needles):
                out[key] = i
    return out


def parse_performance_csv(text: str) -> list[dict]:
    """يحول نص CSV الاستوديو إلى صفوف أداء موحدة (صف لكل فيديو له عنوان)."""
    rows = []
    reader = csv.reader(io.StringIO(text or ""))
    raw = [r for r in reader if any((c or "").strip() for c in r)]
    if len(raw) < 2:
        return rows
    cm = _colmap(raw[0])
    t_idx = cm.get("title", 0)
    for r in raw[1:]:
        title = (r[t_idx] if t_idx < len(r) else "").strip()
        if not title or title.casefold() in ("total", "المجموع"):
            continue
        def g(key):
            i = cm.get(key)
            return _num(r[i]) if i is not None and i < len(r) else None
        rows.append({
            "title": title,
            "views": g("views"),
            "avg_view_pct": g("avg_pct"),
            "viewed_pct": g("viewed_pct"),
            "swiped_pct": g("swiped_pct"),
            "shares": g("shares"),
            "subs_gained": g("subs"),
            "hook": "", "criterion": "", "topic": "",
        })
    return rows


def find_studio_csv(explicit: str = "") -> Path | None:
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    candidates = []
    for d in (REPO_ROOT / "data", HERE, Path.cwd() / "data"):
        if d.is_dir():
            candidates.extend(d.glob("*.csv"))
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


# ---------------------------------------------------------------------------
# YouTube Analytics API (حساب خدمة) — اختياري بالكامل وfail-soft
# ---------------------------------------------------------------------------
def fetch_analytics_api(days: int = 90, channel_id: str = "") -> list[dict]:
    """أداء آخر `days` يوماً عبر Analytics API. يتطلب google-api-python-client + حساب خدمة."""
    creds_path = os.environ.get("YT_ANALYTICS_CREDENTIALS", "").strip()
    chan = (channel_id or os.environ.get("YT_CHANNEL_ID", "")).strip()
    if not creds_path or not chan:
        log("  ! Analytics API: عيّن YT_ANALYTICS_CREDENTIALS (مسار JSON حساب الخدمة) وYT_CHANNEL_ID")
        return []
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
    except ImportError:
        log("  ! Analytics API: مكتبات Google غير مثبتة (pip install google-api-python-client google-auth)")
        return []
    try:
        creds = service_account.Credentials.from_service_account_file(
            creds_path, scopes=["https://www.googleapis.com/auth/yt-analytics.readonly"])
        yt = build("youtubeAnalytics", "v2", credentials=creds)
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=max(days, 1))
        resp = (yt.reports().query(
            ids=f"channel=={chan}",
            startDate=start.isoformat(), endDate=end.isoformat(),
            metrics="views,averageViewPercentage,shares,subscribersGained",
            dimensions="video",
            sort="-views", maxResults=500).execute())
        headers = [h["name"] for h in resp.get("columnHeaders", [])]
        idx = {h: i for i, h in enumerate(headers)}
        titles: dict[str, str] = {}
        try:
            from googleapiclient.discovery import build as build2
            tube = build2("youtube", "v3", credentials=creds)
            vids = [row[idx["video"]] for row in resp.get("rows", []) if "video" in idx]
            for i in range(0, len(vids), 50):
                part = tube.videos().list(part="snippet", id=",".join(vids[i:i + 50])).execute()
                for it in part.get("items", []):
                    titles[it["id"]] = (it.get("snippet") or {}).get("title", "")
        except Exception:
            pass
        rows = []
        for row in resp.get("rows", []):
            def gv(name):
                return float(row[idx[name]]) if name in idx else None
            vid = row[idx["video"]] if "video" in idx else ""
            rows.append({
                "title": titles.get(vid, vid), "views": gv("views"),
                "avg_view_pct": gv("averageViewPercentage"), "viewed_pct": None,
                "swiped_pct": None, "shares": gv("shares"), "subs_gained": gv("subscribersGained"),
                "hook": "", "criterion": "", "topic": "",
            })
        return rows
    except Exception as exc:
        log(f"  ! Analytics API فشل ({type(exc).__name__}): {exc}")
        return []


# ---------------------------------------------------------------------------
# دمج السياق الإبداعي + تقسيم النجاح/الفشل
# ---------------------------------------------------------------------------
def normalize_title(t: str) -> str:
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", " ", str(t or "")).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t, flags=re.UNICODE)).strip()


def load_context(explicit: str = "") -> list[dict]:
    paths = [Path(explicit)] if explicit else CONTEXT_CANDIDATES
    for p in paths:
        try:
            if p and Path(p).is_file():
                data = json.loads(Path(p).read_text(encoding="utf-8"))
                items = data if isinstance(data, list) else (data.get("scripts") or data.get("recent") or [])
                return [x for x in items if isinstance(x, dict)]
        except Exception:
            continue
    return []


def merge_context(rows: list[dict], context: list[dict]) -> list[dict]:
    """يطابق كل صف أداء بأقرب سكربت حديث (عنوان مطابق أو تشابه ≥0.82) وينسخ الهوك/المعيار/الموضوع."""
    norm_ctx = []
    for c in context:
        title = c.get("post_title_en") or c.get("post_title_ar") or c.get("title") or c.get("post_title") or ""
        norm_ctx.append((normalize_title(title), c))
    out = []
    for r in rows:
        nt = normalize_title(r["title"])
        best, best_ratio = None, 0.0
        for nc, c in norm_ctx:
            if not nc:
                continue
            ratio = 1.0 if nc == nt else SequenceMatcher(None, nt, nc).ratio()
            if ratio > best_ratio:
                best, best_ratio = c, ratio
        item = dict(r)
        if best is not None and best_ratio >= 0.82:
            item["hook"] = str(best.get("hook_line") or best.get("hook") or "")
            item["criterion"] = str(best.get("criterion") or "")
            item["topic"] = str(best.get("topic_en") or best.get("topic") or "")
        out.append(item)
    return out


def split_success_failure(rows: list[dict]) -> tuple[list[dict], list[dict], str]:
    """النجاح = أعلى الثلث، الفشل = أدنى الثلث، بمقياس الاحتفاظ إن توفر وإلا بالمشاهدات."""
    primary = "avg_view_pct" if sum(1 for r in rows if r.get("avg_view_pct") is not None) >= 2 else None
    if primary is None and sum(1 for r in rows if r.get("viewed_pct") is not None) >= 2:
        primary = "viewed_pct"  # Viewed vs Swiped Away
    if primary is None:
        primary = "views"
    usable = [r for r in rows if r.get(primary) is not None]
    usable.sort(key=lambda r: -(r.get(primary) or 0))
    n = len(usable)
    if n == 0:
        return [], [], primary
    k = max(1, n // 3)
    return usable[:k], usable[-k:] if n > k else [], primary


def _fmt_row(r: dict, primary: str) -> str:
    bits = [f'"{r["title"]}"']
    for key, label in (("views", "views"), ("avg_view_pct", "avgViewed%"), ("viewed_pct", "viewed%"),
                       ("swiped_pct", "swiped%"), ("shares", "shares"), ("subs_gained", "subs")):
        if r.get(key) is not None:
            bits.append(f"{label}={r[key]:g}")
    if r.get("hook"):
        bits.append(f"hook: {r['hook']}")
    if r.get("criterion"):
        bits.append(f"criterion: {r['criterion']}")
    if r.get("topic"):
        bits.append(f"topic: {r['topic']}")
    return " | ".join(bits)


def build_prompt(successes: list[dict], failures: list[dict], primary: str) -> str:
    s_block = "\n".join(f"  - {_fmt_row(r, primary)}" for r in successes) or "  (none)"
    f_block = "\n".join(f"  - {_fmt_row(r, primary)}" for r in failures) or "  (none)"
    return (
        "A funny-ranking Shorts channel (5 ranked clips, countdown #5 to #1) measured its published videos. "
        f"Ranked mainly by: {primary}.\n\nWINNING videos:\n{s_block}\n\nLOSING videos:\n{f_block}\n\n"
        "Infer 5-10 SHORT practical retention rules a writer can apply when writing hooks, labels, criteria and "
        "titles for the next batches. Base each rule ONLY on patterns actually visible above (wording, hook shape, "
        "topic, swiped-away signals). No generic advice, no invented metrics, one concrete rule per line. "
        "Reply ONLY with a JSON list of strings."
    )


def parse_rules(text: str) -> list[str]:
    text = (text or "").strip()
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        data = json.loads(text[start:end + 1])
    except Exception:
        return []
    return [str(x).strip() for x in data if str(x).strip()][:10]


def infer_rules_gemini(prompt: str) -> list[str]:
    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    if not key:
        log("  ! لا GEMINI_API_KEY؛ ستُحفظ القواعد فارغة مع إحصاءات الأداء")
        return []
    try:
        from google import genai
        client = genai.Client(api_key=key)
        model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
        resp = client.models.generate_content(model=model, contents=prompt)
        return parse_rules(getattr(resp, "text", "") or "")
    except Exception as exc:
        log(f"  ! Gemini فشل ({type(exc).__name__}); تُحفظ القواعد فارغة")
        return []


# ---------------------------------------------------------------------------
def main() -> None:
    load_dotenv_file()
    ap = argparse.ArgumentParser(description="تعلم قواعد الاحتفاظ من أداء القناة الحقيقي إلى learned_rules.json")
    ap.add_argument("--csv", default="", help="مسار ملف YouTube Studio CSV (الافتراضي: أحدث CSV في data/)")
    ap.add_argument("--api", action="store_true", help="السحب عبر YouTube Analytics API (حساب خدمة)")
    ap.add_argument("--days", type=int, default=90, help="نافذة Analytics API بالأيام (الافتراضي 90)")
    ap.add_argument("--channel", default="", help="معرف القناة لوضع --api (أو YT_CHANNEL_ID)")
    ap.add_argument("--context", default="", help="مسار recent_scripts.json (الافتراضي: scripts/ ثم data/)")
    ap.add_argument("--out", default=str(DEFAULT_OUT), help="مسار learned_rules.json الناتج")
    args = ap.parse_args()

    rows: list[dict] = []
    source = "csv"
    if args.api:
        rows = fetch_analytics_api(args.days, args.channel)
        source = "youtube_analytics_api"
    if not rows:
        csv_path = find_studio_csv(args.csv)
        if csv_path is None:
            raise SystemExit("لا CSV في data/ ولا بيانات API. صدّر تقرير Studio (Viewed vs Swiped Away) إلى data/ "
                             "أو شغّل --api مع حساب خدمة.")
        rows = parse_performance_csv(csv_path.read_text(encoding="utf-8", errors="replace"))
        source = f"studio_csv:{csv_path.name}"
        log(f"CSV: {csv_path} ({len(rows)} فيديو)")
    if not rows:
        raise SystemExit("لم تُوجد صفوف أداء قابلة للاستخدام في المصدر.")

    context = load_context(args.context)
    if context:
        rows = merge_context(rows, context)
        matched = sum(1 for r in rows if r.get("hook") or r.get("criterion"))
        log(f"سياق recent_scripts: {len(context)} سكربت | طُوبق {matched}/{len(rows)} فيديو")
    successes, failures, primary = split_success_failure(rows)
    log(f"المقياس الرئيسي: {primary} | ناجحة: {len(successes)} | فاشلة: {len(failures)}")
    rules = infer_rules_gemini(build_prompt(successes, failures, primary)) if (successes or failures) else []

    learned = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "primary_metric": primary,
        "n_videos": len(rows),
        "successes": [r["title"] for r in successes],
        "failures": [r["title"] for r in failures],
        "rules": rules,
    }
    out = Path(args.out).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(learned, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"حُفظ {len(rules)} قاعدة في {out}")
    for r in rules:
        log(f"  • {r}")


if __name__ == "__main__":
    main()
