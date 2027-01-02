#!/usr/bin/env python3
"""Fetch real daily Current Affairs (5x5 = 25) and Today in History (4 items).

Uses Python 3 standard library only (no external dependencies) so it runs
cleanly inside GitHub Actions on a daily cron schedule (6:00 AM IST).
Writes data/current-affairs.json.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OUT_PATH = ROOT / "data" / "current-affairs.json"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ITEMS_PER_CATEGORY = 5

CATEGORIES: list[dict[str, str]] = [
    {
        "id": "national",
        "label": "National",
        "labelBn": "জাতীয়",
        "examTag": "GS Prelims & Mains",
        "url": "https://news.google.com/rss/headlines/section/topic/NATION?hl=en-IN&gl=IN&ceid=IN:en",
    },
    {
        "id": "international",
        "label": "International",
        "labelBn": "আন্তর্জাতিক",
        "examTag": "International Affairs",
        "url": "https://news.google.com/rss/headlines/section/topic/WORLD?hl=en-IN&gl=IN&ceid=IN:en",
    },
    {
        "id": "sports",
        "label": "Sports",
        "labelBn": "খেলাধুলা",
        "examTag": "Sports GK",
        "url": "https://news.google.com/rss/headlines/section/topic/SPORTS?hl=en-IN&gl=IN&ceid=IN:en",
    },
    {
        "id": "awards_events",
        "label": "Awards, Obituary & Events",
        "labelBn": "পুরস্কার, প্রয়াণ ও দিন",
        "examTag": "Appointments / Awards / Obituary",
        "url": "https://news.google.com/rss/search?q=India+(award+OR+appointed+OR+%22passes+away%22+OR+obituary+OR+summit+OR+ISRO+OR+scheme)+when:3d&hl=en-IN&gl=IN&ceid=IN:en",
    },
    {
        "id": "wb_economy",
        "label": "WB & Economy",
        "labelBn": "পশ্চিমবঙ্গ ও অর্থনীতি",
        "examTag": "WBPSC & Economy",
        "url": "https://news.google.com/rss/search?q=(%22West+Bengal%22+OR+RBI+OR+%22Indian+economy%22)+when:3d&hl=en-IN&gl=IN&ceid=IN:en",
    },
]

TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
NORM_RE = re.compile(r"[^a-z0-9]+")


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = TAG_RE.sub(" ", text)
    return WS_RE.sub(" ", text).strip()


def split_headline_source(raw_title: str, feed_source: str = "") -> tuple[str, str]:
    title = clean_text(raw_title)
    source = clean_text(feed_source)
    if " - " in title:
        left, right = title.rsplit(" - ", 1)
        if left.strip() and right.strip() and len(right.strip()) <= 60:
            title = left.strip()
            if not source:
                source = right.strip()
    return title, source or "Google News India"


def normalize_key(headline: str) -> str:
    cleaned = NORM_RE.sub(" ", headline.lower()).strip()
    tokens = cleaned.split()
    return " ".join(tokens[:10])


def format_pub_date(raw_date: str, fallback: dt.datetime) -> str:
    if raw_date:
        try:
            parsed = email.utils.parsedate_to_datetime(raw_date)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=dt.timezone.utc)
            return parsed.astimezone(IST).strftime("%d %b %Y")
        except (TypeError, ValueError):
            pass
    return fallback.strftime("%d %b %Y")


OBIT_RE = re.compile(r"\b(passes away|passed away|obituary|dies|died|demise|death of)\b", re.I)
AWARD_RE = re.compile(r"\b(award|awards|prize|honour|honor|medal|nobel|padma|bharat ratna)\b", re.I)
APPOINT_RE = re.compile(r"\b(appointed|appoints|appointment|ceo|director general|governor|chairman|chief justice|named head)\b", re.I)
ISRO_RE = re.compile(r"\b(isro|space sector|satellite|spacecraft|launch vehicle|mission)\b", re.I)
EVENT_RE = re.compile(r"\b(summit|conference|festival|scheme|yojana|bill|policy|initiative|deadline)\b", re.I)
WB_RE = re.compile(r"\b(west bengal|kolkata|bengal|wbpsc|wbcs|howrah|siliguri|sundarban|darjeeling|ashoknagar)\b", re.I)
ECON_RE = re.compile(r"\b(rbi|gdp|inflation|bank|banks|loan|loans|repo|gst|budget|rupee|sebi|economy|economic|export|fiscal)\b", re.I)
SKIP_HEADLINE_RE = re.compile(r"(live cricket score, schedule|latest news, stats & videos|match predictions|fantasy tips)", re.I)


def detect_exam_tag(cat_id: str, default_tag: str, headline: str) -> str:
    if cat_id == "awards_events":
        if OBIT_RE.search(headline):
            return "Obituary"
        if AWARD_RE.search(headline):
            return "Awards & Honours"
        if APPOINT_RE.search(headline):
            return "Appointments"
        if ISRO_RE.search(headline):
            return "Science & ISRO"
        if EVENT_RE.search(headline):
            return "Events & Schemes"
    elif cat_id == "wb_economy":
        if WB_RE.search(headline):
            return "West Bengal Special"
        if ECON_RE.search(headline):
            return "Economy & Banking"
    return default_tag


def load_previous_payload() -> dict[str, Any]:
    if not OUT_PATH.exists():
        return {}
    try:
        data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_previous(prev_payload: dict[str, Any] | None = None) -> dict[str, list[dict[str, Any]]]:
    data = prev_payload if prev_payload is not None else load_previous_payload()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in data.get("items", []):
        cid = item.get("categoryId") or ""
        grouped.setdefault(cid, []).append(item)
    return grouped


def fetch_rss(url: str, timeout: int = 10) -> list[ET.Element]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; NextAspirationsBot/1.0; +https://nextaspirations.com)",
            "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    root = ET.fromstring(raw)
    return root.findall("./channel/item")


def parse_item(elem: ET.Element, cat: dict[str, str], now_ist: dt.datetime, seen_keys: set[str], idx: int) -> dict[str, Any] | None:
    raw_title = elem.findtext("title") or ""
    source_el = elem.find("source")
    feed_source = source_el.text if source_el is not None and source_el.text else ""
    headline, source = split_headline_source(raw_title, feed_source)

    if not headline or len(headline) < 18 or SKIP_HEADLINE_RE.search(headline):
        return None
    key = normalize_key(headline)
    if not key or key in seen_keys:
        return None

    link = (elem.findtext("link") or "").strip()
    if not link.startswith(("http://", "https://")):
        return None

    pub_date = format_pub_date(elem.findtext("pubDate") or "", now_ist)
    exam_tag = detect_exam_tag(cat["id"], cat["examTag"], headline)

    raw_desc = clean_text(elem.findtext("description") or "")
    summary = ""
    if raw_desc and raw_desc.lower() != headline.lower():
        cleaned_desc = re.sub(r"\s+" + re.escape(source) + r"$", "", raw_desc).strip()
        if len(cleaned_desc) > len(headline) + 25 and headline[:25].lower() not in cleaned_desc.lower():
            summary = cleaned_desc[:220].rstrip() + ("..." if len(cleaned_desc) > 220 else "")

    seen_keys.add(key)
    return {
        "id": f"{cat['id']}-{idx}",
        "categoryId": cat["id"],
        "category": cat["label"],
        "categoryBn": cat["labelBn"],
        "headline": headline,
        "source": source,
        "pubDate": pub_date,
        "link": link,
        "examTag": exam_tag,
        "summary": summary,
    }


def build_category_items(
    cat: dict[str, str],
    now_ist: dt.datetime,
    seen_keys: set[str],
    previous_items: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], bool]:
    """Return (items, used_live_feed)."""
    try:
        xml_items = fetch_rss(cat["url"], timeout=10)
    except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError) as exc:
        print(f"[warn] {cat['id']} fetch failed ({exc}); preserving previous items", file=sys.stderr)
        kept = previous_items[:ITEMS_PER_CATEGORY]
        for it in kept:
            seen_keys.add(normalize_key(it.get("headline", "")))
        return kept, False

    results: list[dict[str, Any]] = []
    # For WB & Economy, pull up to 2 West Bengal items first so state-level exam prep stays balanced
    if cat["id"] == "wb_economy":
        try:
            wb_xml = fetch_rss("https://news.google.com/rss/search?q=%22West+Bengal%22+government+OR+scheme+OR+Kolkata+OR+exam+when:3d&hl=en-IN&gl=IN&ceid=IN:en", timeout=10)
            for elem in wb_xml:
                item = parse_item(elem, cat, now_ist, seen_keys, len(results) + 1)
                if item:
                    item["examTag"] = "West Bengal Special"
                    results.append(item)
                if len(results) >= 2:
                    break
        except (urllib.error.URLError, TimeoutError, ET.ParseError, OSError):
            pass

    for elem in xml_items:
        if len(results) >= ITEMS_PER_CATEGORY:
            break
        item = parse_item(elem, cat, now_ist, seen_keys, len(results) + 1)
        if item:
            results.append(item)

    if len(results) < ITEMS_PER_CATEGORY and previous_items:
        for prev in previous_items:
            key = normalize_key(prev.get("headline", ""))
            if key and key not in seen_keys:
                seen_keys.add(key)
                results.append(prev)
            if len(results) >= ITEMS_PER_CATEGORY:
                break

    return results[:ITEMS_PER_CATEGORY], True


HISTORY_LIMIT = 4
HISTORY_ENDPOINTS = (
    "https://api.wikimedia.org/feed/v1/wikipedia/en/onthisday/all/{mm:02d}/{dd:02d}",
    "https://en.wikipedia.org/api/rest_v1/feed/onthisday/all/{mm:02d}/{dd:02d}",
)
INDIA_POS_RE = re.compile(
    r"\b(india|indian|bharat|bengal|calcutta|kolkata|delhi|new delhi|mumbai|bombay|madras|chennai|"
    r"punjab|assam|odisha|orissa|bihar|kerala|maharashtra|gujarat|rajasthan|hyderabad|mysore|kashmir|"
    r"isro|drdo|rbi|sebi|lok sabha|rajya sabha|constituent assembly|constitution of india|"
    r"mahatma gandhi|subhas chandra bose|netaji|rabindranath tagore|swami vivekananda|ambedkar|"
    r"jawaharlal nehru|nehru|sardar patel|bhagat singh|vidyasagar|ram mohan roy|aurobindo|tilak|lajpat rai|"
    r"sarojini naidu|apj abdul kalam|cv raman|homi bhabha|vikram sarabhai|satyendra nath bose|"
    r"mughal|maurya|ashoka|gupta|chola|maratha|sikh|british raj|east india company|satyagraha|"
    r"dandi|quit india|non-cooperation|swadeshi|jallianwala|chandrayaan|mangalyaan|pokhran|"
    r"padma vibhushan|padma bhushan|padma shri|bharat ratna|param vir chakra)\b",
    re.I,
)
INDIA_FALSE_RE = re.compile(
    r"\b(american indian|northwest indian|west indies|west indian|indiana|indianapolis|red indian|plains indians)\b",
    re.I,
)
HISTORY_UNSUITABLE_RE = re.compile(
    r"\b(serial killer|rapist|porn|pornographic|stripper|playboy|mass shooting|school shooting|child murder|bomb blast|fatally wounds|murdered)\b",
    re.I,
)
HISTORY_GK_RE = re.compile(
    r"\b(spacecraft|satellite|moon|mars|comet|nasa|esa|nobel|treaty|united nations|unesco|who|wto|"
    r"constitution|republic|independence|revolution|invention|invented|discovered|discovery|first|"
    r"vaccine|penicillin|telescope|olympic|world war|antarctica|canal|railway|university|academy|established|establishes|founded)\b",
    re.I,
)
HISTORY_SCIENCE_RE = re.compile(
    r"\b(spacecraft|satellite|moon|mars|comet|nasa|esa|nobel|vaccine|penicillin|invented|invention|discovered|discovery|telescope|rocket|orbit|physics|chemistry)\b",
    re.I,
)
HISTORY_BENGAL_CORE_RE = re.compile(
    r"\b(bengal|kolkata|calcutta|netaji|subhas chandra bose|tagore|vivekananda|vidyasagar|ram mohan roy|"
    r"bharat ratna|padma vibhushan|constitution|constituent assembly|isro|gandhi|ambedkar|quit india|satyagraha|chandrayaan|mangalyaan)\b",
    re.I,
)
HISTORY_EXCLUDED_PERSON_RE = re.compile(
    r"\b(actor|actress|model|youtuber|rapper|footballer|cricketer|television|singer|songwriter|producer|comedian)\b",
    re.I,
)
HISTORY_NOTABLE_ROLE_RE = re.compile(
    r"\b(founded|founder|reformer|philosopher|monk|scientist|physicist|mathematician|freedom|activist|"
    r"prime minister|president|chief minister|governor|nobel|bharat ratna|padma|constitution|poet|independence|statesman|leader)\b",
    re.I,
)
PICTURED_RE = re.compile(r"\s*\((?:[^)]*\b(?:pictured|shown|depicted)\b[^)]*)\)", re.I)
GENERIC_HISTORY_TITLES = {
    "india", "united states", "united kingdom", "france", "germany", "russia", "soviet union",
    "china", "japan", "england", "london", "new york city", "paris", "world war ii", "world war i",
}


def clean_history_blurb(text: str) -> str:
    cleaned = PICTURED_RE.sub("", text or "")
    cleaned = WS_RE.sub(" ", cleaned).strip()
    if cleaned and not cleaned.endswith((".", "!", "?")):
        cleaned += "."
    return cleaned


def is_india_gk(text: str) -> bool:
    stripped = INDIA_FALSE_RE.sub(" ", text)
    return bool(INDIA_POS_RE.search(stripped))


def pick_history_title(item: dict[str, Any], bucket: str) -> tuple[str, str]:
    pages = item.get("pages") or []
    if bucket in ("births", "deaths") and pages:
        p0 = pages[0]
        raw_t = (p0.get("normalizedtitle") or p0.get("title") or "").replace("_", " ").strip()
        url = (p0.get("content_urls") or {}).get("desktop", {}).get("page") or ""
        if raw_t:
            prefix = "Birth of " if bucket == "births" else "Remembering "
            return f"{prefix}{raw_t}", url
    for p in pages:
        raw_t = (p.get("normalizedtitle") or p.get("title") or "").replace("_", " ").strip()
        low = raw_t.lower()
        if not raw_t or low in GENERIC_HISTORY_TITLES or low.startswith("list of ") or len(raw_t) < 3:
            continue
        if re.fullmatch(r"\d{1,4}", raw_t):
            continue
        url = (p.get("content_urls") or {}).get("desktop", {}).get("page") or ""
        return raw_t, url
    if pages:
        p0 = pages[0]
        raw_t = (p0.get("normalizedtitle") or p0.get("title") or "").replace("_", " ").strip()
        url = (p0.get("content_urls") or {}).get("desktop", {}).get("page") or ""
        if raw_t:
            return raw_t, url
    return clean_history_blurb(item.get("text", ""))[:56].rstrip(".,;:"), ""


def _words_overlap(a: str, b: str) -> int:
    wa = set(re.findall(r"[a-z0-9]{4,}", a.lower()))
    wb = set(re.findall(r"[a-z0-9]{4,}", b.lower()))
    return len(wa & wb)


def fetch_onthisday_json(mm: int, dd: int, timeout: int = 12) -> dict[str, Any] | None:
    headers = {
        "User-Agent": "NextAspirationsBot/1.0 (https://nextaspirations.com)",
        "Accept": "application/json",
    }
    for tmpl in HISTORY_ENDPOINTS:
        url = tmpl.format(mm=mm, dd=dd)
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict):
                    return data
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
            print(f"[warn] On This Day fetch failed from {url}: {exc}", file=sys.stderr)
    return None


def curate_history_events(data: dict[str, Any], now_ist: dt.datetime) -> list[dict[str, Any]]:
    month_short = now_ist.strftime("%b")
    day_str = f"{now_ist.day:02d}"
    events_pool: list[tuple[int, int, dict[str, Any]]] = []
    people_pool: list[tuple[int, int, dict[str, Any]]] = []
    seen_keys: set[tuple[int, str]] = set()

    buckets = (
        ("selected", 38, False),
        ("events", 30, False),
        ("holidays", 26, False),
        ("births", 18, True),
        ("deaths", 14, True),
    )

    for bucket, base_w, is_person in buckets:
        for it in data.get(bucket) or []:
            year = it.get("year")
            if bucket == "holidays":
                year = now_ist.year
            raw_text = clean_history_blurb(it.get("text", ""))
            if not raw_text or HISTORY_UNSUITABLE_RE.search(raw_text):
                continue
            if not is_person and bucket != "holidays" and (not isinstance(year, int) or year < 100):
                continue
            if is_person and (not isinstance(year, int) or year < 1000):
                continue

            india = is_india_gk(raw_text)
            if is_person:
                if not india:
                    continue
                if HISTORY_EXCLUDED_PERSON_RE.search(raw_text) and not HISTORY_BENGAL_CORE_RE.search(raw_text):
                    continue
                if not (year < 1940 or HISTORY_NOTABLE_ROLE_RE.search(raw_text)):
                    continue

            score = base_w
            if india:
                score += 60
                if HISTORY_BENGAL_CORE_RE.search(raw_text):
                    score += 28
            if HISTORY_GK_RE.search(raw_text):
                score += 18
            if is_person:
                if HISTORY_NOTABLE_ROLE_RE.search(raw_text):
                    score += 20
                if year < 1940:
                    score += 24
                elif year >= 1965:
                    score -= 22

            title, link = pick_history_title(it, bucket)
            dedup = (int(year) if isinstance(year, int) else 0, title.lower()[:24])
            if dedup in seen_keys:
                continue
            seen_keys.add(dedup)

            tag = (
                "India GK"
                if india
                else ("Science & Space" if HISTORY_SCIENCE_RE.search(raw_text) else "World History")
            )
            year_label = f"{day_str} {month_short}" if bucket == "holidays" else f"{day_str} {month_short} {year}"
            entry = {
                "year": year_label,
                "title": title,
                "desc": raw_text,
                "tag": tag,
                "url": link,
                "_bucket": bucket,
                "_year": int(year) if isinstance(year, int) else 0,
                "_india": india,
            }
            if is_person:
                people_pool.append((score, -entry["_year"], entry))
            else:
                events_pool.append((score, -entry["_year"], entry))

    # Higher score first; tie-break toward earlier historical year for timeless GK icons
    events_pool.sort(key=lambda x: (-x[0], -x[1]))
    people_pool.sort(key=lambda x: (-x[0], -x[1]))

    def is_dup(candidate: dict[str, Any], chosen: list[dict[str, Any]]) -> bool:
        for existing in chosen:
            if existing["_year"] == candidate["_year"] and _words_overlap(existing["desc"], candidate["desc"]) >= 3:
                return True
            if existing["title"].lower() == candidate["title"].lower():
                return True
        return False

    picked: list[dict[str, Any]] = []

    # 1. Pick top India GK events first (up to 2)
    for _, _, entry in events_pool:
        if entry["_india"] and not is_dup(entry, picked):
            picked.append(entry)
            if sum(1 for x in picked if x["_india"]) >= 2 or len(picked) >= HISTORY_LIMIT:
                break

    # 2. Pick up to 1 distinguished historical India personality (more only if events pool is thin)
    if len(picked) < HISTORY_LIMIT and people_pool:
        for _, _, entry in people_pool:
            if not is_dup(entry, picked):
                picked.append(entry)
                break

    # 3. Balance with landmark Science & Space / World History events
    for _, _, entry in events_pool:
        if not entry["_india"] and entry["tag"] == "Science & Space" and not is_dup(entry, picked):
            picked.append(entry)
            if len(picked) >= HISTORY_LIMIT:
                break

    for _, _, entry in events_pool:
        if len(picked) >= HISTORY_LIMIT:
            break
        if not is_dup(entry, picked):
            picked.append(entry)

    # 4. If still short of 4, allow one more notable personality
    if len(picked) < HISTORY_LIMIT:
        for _, _, entry in people_pool:
            if len(picked) >= HISTORY_LIMIT:
                break
            if not is_dup(entry, picked):
                picked.append(entry)

    cleaned: list[dict[str, Any]] = []
    for entry in picked[:HISTORY_LIMIT]:
        cleaned.append(
            {
                "year": entry["year"],
                "title": entry["title"],
                "desc": entry["desc"],
                "tag": entry["tag"],
                "url": entry["url"],
            }
        )
    return cleaned


def fetch_today_in_history(now_ist: dt.datetime, previous_history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    data = fetch_onthisday_json(now_ist.month, now_ist.day)
    if data:
        curated = curate_history_events(data, now_ist)
        if curated:
            return curated, True
    if previous_history:
        return previous_history[:HISTORY_LIMIT], False
    return [], False


def main() -> int:
    now_ist = dt.datetime.now(IST)
    prev_payload = load_previous_payload()
    previous = load_previous(prev_payload)
    previous_history = prev_payload.get("historyEvents") if isinstance(prev_payload.get("historyEvents"), list) else []
    seen_keys: set[str] = set()
    all_items: list[dict[str, Any]] = []
    live_count = 0

    cat_summary: list[dict[str, Any]] = []
    for cat in CATEGORIES:
        cat_items, was_live = build_category_items(cat, now_ist, seen_keys, previous.get(cat["id"], []))
        if was_live:
            live_count += 1
        all_items.extend(cat_items)
        cat_summary.append(
            {
                "id": cat["id"],
                "label": cat["label"],
                "labelBn": cat["labelBn"],
                "count": len(cat_items),
            }
        )
        print(f"[ok] {cat['id']}: {len(cat_items)} items (live={was_live})")

    if not all_items:
        print("[error] No items fetched and no previous cache available.", file=sys.stderr)
        return 1

    history_items, history_live = fetch_today_in_history(now_ist, previous_history)
    print(f"[ok] history: {len(history_items)} items (live={history_live})")

    payload = {
        "updatedAtISO": now_ist.isoformat(timespec="seconds"),
        "displayDate": now_ist.strftime("%d %B %Y"),
        "displayTime": now_ist.strftime("%I:%M %p IST"),
        "totalCount": len(all_items),
        "liveFeeds": live_count,
        "historyDateKey": now_ist.strftime("%m-%d") if history_live else (prev_payload.get("historyDateKey") or now_ist.strftime("%m-%d")),
        "historyDisplayDate": now_ist.strftime("%d %B") if history_live else (prev_payload.get("historyDisplayDate") or now_ist.strftime("%d %B")),
        "historyEvents": history_items,
        "categories": cat_summary,
        "items": all_items,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[done] Wrote {len(all_items)} CA items + {len(history_items)} history events to {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
