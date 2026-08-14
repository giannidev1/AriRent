#!/usr/bin/env python3
"""
The Justrite Daily — bi-weekly newsletter builder.

Pipeline:
  1. Load sources.yml (feeds + section/highlight keyword taxonomy).
  2. Fetch every feed (RSS/Atom + Federal Register JSON API), resiliently.
  3. Normalize + de-duplicate items into a common shape.
  4. Score each item against the six sections; assign it to its best section.
  5. Flag revenue-critical items ("Top signals") via the highlight keywords.
  6. Render a static site (site/index.html) from the Jinja template.
  7. Write newsletter/data/latest.json so the site is reproducible offline.

Design goals: never crash on a dead feed, no secrets required, deterministic
output given the same inputs. Run it with:  python newsletter/build.py
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode

import feedparser
import requests
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SITE_DIR = ROOT / "site"
DATA_DIR = HERE / "data"
TEMPLATE_DIR = HERE / "templates"

FR_API = "https://www.federalregister.gov/api/v1/documents.json"


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------
def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def clean_text(raw: str, limit: int = 240) -> str:
    """Strip HTML tags/entities from a summary and trim to a snippet."""
    if not raw:
        return ""
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip(",.;:") + "…"
    return text


def parse_date(entry) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        val = getattr(entry, attr, None) or (entry.get(attr) if hasattr(entry, "get") else None)
        if val:
            try:
                return datetime.fromtimestamp(time.mktime(val), tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def fetch_rss(feed: dict, settings: dict) -> list[dict]:
    url = feed["url"]
    headers = {"User-Agent": settings["user_agent"]}
    resp = requests.get(url, headers=headers, timeout=settings["request_timeout"])
    resp.raise_for_status()
    parsed = feedparser.parse(resp.content)
    items = []
    for entry in parsed.entries:
        summary = entry.get("summary", "") or (
            entry.get("content", [{}])[0].get("value", "") if entry.get("content") else ""
        )
        items.append(
            {
                "title": clean_text(entry.get("title", ""), 200),
                "url": entry.get("link", ""),
                "summary": clean_text(summary, 260),
                "date": parse_date(entry),
                "source": feed["name"],
                "default_section": feed["default_section"],
            }
        )
    return items


def fetch_federalregister(feed: dict, settings: dict, window_days: int) -> list[dict]:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=window_days)).date().isoformat()
    params = [
        ("per_page", "40"),
        ("order", "newest"),
        ("conditions[agencies][]", feed["agency"]),
        ("conditions[publication_date][gte]", cutoff),
    ]
    for field in ("title", "abstract", "html_url", "publication_date", "type"):
        params.append(("fields[]", field))
    if feed.get("term"):
        params.append(("conditions[term]", feed["term"]))
    url = f"{FR_API}?{urlencode(params)}"
    headers = {"User-Agent": settings["user_agent"]}
    resp = requests.get(url, headers=headers, timeout=settings["request_timeout"])
    resp.raise_for_status()
    payload = resp.json()
    items = []
    for doc in payload.get("results", []):
        date = None
        if doc.get("publication_date"):
            try:
                date = datetime.fromisoformat(doc["publication_date"]).replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        doc_type = doc.get("type", "")
        title = doc.get("title", "")
        prefix = f"[{doc_type}] " if doc_type else ""
        items.append(
            {
                "title": clean_text(prefix + title, 220),
                "url": doc.get("html_url", ""),
                "summary": clean_text(doc.get("abstract", ""), 260),
                "date": date,
                "source": feed["name"],
                "default_section": feed["default_section"],
            }
        )
    return items


def fetch_all(config: dict) -> tuple[list[dict], dict]:
    settings = config["settings"]
    window = settings["window_days"]
    rules_window = settings.get("rules_window_days", window)
    items: list[dict] = []
    stats = {"ok": 0, "failed": 0, "total": 0, "failures": []}

    for feed in config["feeds"]:
        stats["total"] += 1
        try:
            if feed["type"] == "federalregister":
                fetched = fetch_federalregister(feed, settings, rules_window)
            else:
                fetched = fetch_rss(feed, settings)
            items.extend(fetched)
            stats["ok"] += 1
            log(f"OK   {feed['name']}: {len(fetched)} items")
        except Exception as exc:  # never let one feed break the build
            stats["failed"] += 1
            stats["failures"].append(feed["name"])
            log(f"SKIP {feed['name']}: {exc}")
    return items, stats


# ---------------------------------------------------------------------------
# Scoring / assignment
# ---------------------------------------------------------------------------
def score_against(text: str, keywords: list[str]) -> tuple[int, list[str]]:
    hits = []
    score = 0
    for kw in keywords:
        if kw in text:
            score += 1
            hits.append(kw)
    return score, hits


def assign_sections(items: list[dict], config: dict) -> None:
    sections = config["sections"]
    highlight_kws = [h.lower() for h in config["highlights"]]
    for item in items:
        blob = f"{item['title']} {item['summary']}".lower()
        best_id, best_score, best_hits = None, 0, []
        for section in sections:
            score, hits = score_against(blob, [k.lower() for k in section["keywords"]])
            # small nudge toward the feed's native section to break ties
            if section["id"] == item["default_section"]:
                score += 0.5
            if score > best_score:
                best_id, best_score, best_hits = section["id"], score, hits
        if best_id is None:
            best_id = item["default_section"]
        item["section"] = best_id
        item["tags"] = best_hits[:4]
        hscore, hhits = score_against(blob, highlight_kws)
        item["highlighted"] = hscore > 0
        item["highlight_hits"] = hhits
        item["rank"] = best_score + hscore * 2  # highlights sort to the top


# Titles we never want in an executive digest (ads, house promos).
NOISE_RE = re.compile(r"^\s*(sponsored|advertisement|webinar|podcast)\b[:\-]?", re.I)


def is_noise(item: dict) -> bool:
    return bool(NOISE_RE.match(item.get("title", "")))


def dedupe(items: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for item in items:
        if is_noise(item):
            continue
        key = (item["url"] or item["title"]).strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def within_window(items: list[dict], settings: dict) -> list[dict]:
    window = max(settings["window_days"], settings.get("rules_window_days", 0))
    cutoff = datetime.now(timezone.utc) - timedelta(days=window)
    kept = []
    for item in items:
        if item["date"] is None or item["date"] >= cutoff:
            kept.append(item)
    return kept


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def human_date(dt: datetime | None) -> str:
    return dt.strftime("%b %-d, %Y") if dt else "—"


def build_context(items: list[dict], config: dict, stats: dict) -> dict:
    settings = config["settings"]
    now = datetime.now(timezone.utc)

    def sort_key(it):
        return (it["rank"], it["date"] or datetime.min.replace(tzinfo=timezone.utc))

    sections_out = []
    for section in config["sections"]:
        sec_items = [i for i in items if i["section"] == section["id"]]
        sec_items.sort(key=sort_key, reverse=True)
        sec_items = sec_items[: settings["max_per_section"]]
        sections_out.append(
            {
                "id": section["id"],
                "title": section["title"],
                "dek": section["dek"],
                "entries": [render_item(i) for i in sec_items],
                "count": len(sec_items),
            }
        )

    highlights = [i for i in items if i["highlighted"]]
    highlights.sort(key=sort_key, reverse=True)
    highlights = [render_item(i) for i in highlights[: settings["max_highlights"]]]

    return {
        "edition_date": now.strftime("%B %-d, %Y"),
        "generated_at": now.strftime("%Y-%m-%d %H:%M UTC"),
        "next_edition": next_edition_label(now),
        "stats": {
            "sources_ok": stats["ok"],
            "sources_total": stats["total"],
            "items_total": len(items),
        },
        "highlights": highlights,
        "sections": sections_out,
    }


def render_item(item: dict) -> dict:
    return {
        "title": item["title"] or "(untitled)",
        "url": item["url"],
        "summary": item["summary"],
        "source": item["source"],
        "date": human_date(item["date"]),
        "tags": item["tags"],
        "highlighted": item["highlighted"],
    }


def next_edition_label(now: datetime) -> str:
    """Newsletter runs on the 1st and 15th."""
    if now.day < 15:
        nxt = now.replace(day=15)
    elif now.month == 12:
        nxt = now.replace(year=now.year + 1, month=1, day=1)
    else:
        nxt = now.replace(month=now.month + 1, day=1)
    return nxt.strftime("%B %-d, %Y")


def render_site(context: dict) -> None:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATE_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("index.html.j2")
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    (SITE_DIR / "index.html").write_text(template.render(**context), encoding="utf-8")
    log(f"Wrote {SITE_DIR / 'index.html'}")


def write_data(context: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "latest.json").write_text(
        json.dumps(context, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    log(f"Wrote {DATA_DIR / 'latest.json'}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main() -> int:
    config = yaml.safe_load((HERE / "sources.yml").read_text(encoding="utf-8"))
    log("Fetching feeds…")
    items, stats = fetch_all(config)
    items = dedupe(items)
    items = within_window(items, config["settings"])
    assign_sections(items, config)
    log(f"Collected {len(items)} items from {stats['ok']}/{stats['total']} sources")

    context = build_context(items, config, stats)
    render_site(context)
    write_data(context)

    # Copy the original source stack alongside the site if present.
    stack = ROOT / "newsletter" / "source-stack.html"
    if stack.exists():
        (SITE_DIR / "sources.html").write_text(stack.read_text(encoding="utf-8"), encoding="utf-8")
        log("Copied source-stack.html -> site/sources.html")

    if stats["ok"] == 0:
        log("ERROR: every feed failed — not publishing an empty edition")
        return 1
    log("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
