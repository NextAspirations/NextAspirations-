#!/usr/bin/env python3
"""Fetch real daily Current Affairs across 5 exam-focused categories.

Uses Python 3 standard library only (no external dependencies) so it runs
cleanly inside GitHub Actions on a daily cron schedule (6:00 AM IST).
Writes data/current-affairs.json (25 items: 5 per category).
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


def load_previous() -> dict[str, list[dict[str, Any]]]:
    if not OUT_PATH.exists():
        return {}
    try:
        data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in data.get("items", []):
            cid = item.get("categoryId") or ""
            grouped.setdefault(cid, []).append(item)
        return grouped
    except (OSError, json.JSONDecodeError):
        return {}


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


def main() -> int:
    now_ist = dt.datetime.now(IST)
    previous = load_previous()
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

    payload = {
        "updatedAtISO": now_ist.isoformat(timespec="seconds"),
        "displayDate": now_ist.strftime("%d %B %Y"),
        "displayTime": now_ist.strftime("%I:%M %p IST"),
        "totalCount": len(all_items),
        "liveFeeds": live_count,
        "categories": cat_summary,
        "items": all_items,
    }

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[done] Wrote {len(all_items)} items to {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
