"""Official Swiss airline news feed (SWISS, Edelweiss, Helvetic, Chair).

Used by both the mobile News tab and the desktop News page. Sources:
  * https://newsroom.swiss.com/en/
  * https://newsroom.flyedelweiss.com/en/
  * https://www.helvetic.com/en/mediacentre/mediarelease
  * https://www.chair.ch/en/about-chair/media
"""
from __future__ import annotations

import html as html_lib
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from urllib.parse import urlparse

SOURCES = (
    {"key": "swiss", "name": "SWISS", "url": "https://newsroom.swiss.com/en/"},
    {"key": "edelweiss", "name": "Edelweiss", "url": "https://newsroom.flyedelweiss.com/en/"},
    {"key": "helvetic", "name": "Helvetic", "url": "https://www.helvetic.com/en/mediacentre/mediarelease"},
    {"key": "chair", "name": "Chair", "url": "https://www.chair.ch/en/about-chair/media"},
)
REFRESH_SECONDS = 900.0
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"

_items: list[dict] = []
_updated_at: str = ""
_error: str = ""
_at: float = 0.0

_MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}


def items() -> list[dict]:
    return list(_items)


def updated_at() -> str:
    return _updated_at


def error() -> str:
    return _error


def source_list() -> list[dict]:
    return [dict(s) for s in SOURCES]


def _strip(value: Any, limit: int = 260) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", str(value or ""))
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "\u2026"
    return text


def _parse_presspage(html_text: str, base_url: str, source_name: str) -> list[dict]:
    out: list[dict] = []
    blocks = re.findall(r'<li class="pp-newsreel-slider-item">(.*?)</li>', html_text, re.S)
    for block in blocks:
        link_m = re.search(r'class="pp-newsreel-slider-link"\s+href="([^"]+)"', block) or re.search(
            r'href="([^"]+)"\s+class="pp-newsreel-slider-link"', block
        )
        title_m = re.search(r'<h2 class="pp-newsreel-slider-heading">(.*?)</h2>', block, re.S)
        if not link_m or not title_m:
            continue
        link = html_lib.unescape(link_m.group(1)).strip()
        if link.startswith("/"):
            link = base_url.split("/en/")[0] + link
        title = _strip(title_m.group(1), 190)
        img_m = re.search(r'background-image:url\(([^)]+)\)', block)
        image = html_lib.unescape(img_m.group(1)).strip(" '\"") if img_m else ""
        day = re.search(r'pp-newsreel-slider-date-day[^>]*>(.*?)</div>', block, re.S)
        month = re.search(r'pp-newsreel-slider-date-month[^>]*>(.*?)</div>', block, re.S)
        year = re.search(r'pp-newsreel-slider-date-year[^>]*>(.*?)</div>', block, re.S)
        hm = re.search(r'pp_release_time[^>]*>(.*?)</span>', block, re.S)
        published = ""
        try:
            mo = _MONTHS.get(_strip(month.group(1) if month else "", 20).lower(), 0)
            d = int(_strip(day.group(1) if day else "", 4))
            y = int(_strip(year.group(1) if year else "", 6))
            hhmm = _strip(hm.group(1) if hm else "00:00", 8) or "00:00"
            hh, mm = (int(x) for x in hhmm.split(":")[:2])
            published = datetime(y, mo, d, hh, mm, tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        except Exception:  # noqa: BLE001
            published = ""
        intro_m = re.search(r'<div class="pp-newsreel-slider-intro">(.*?)</div>', block, re.S)
        summary = _strip(intro_m.group(1) if intro_m else "", 260)
        tags = [_strip(x, 40) for x in re.findall(r'class="release_tags_link"[^>]*>(.*?)</a>', block, re.S)]
        out.append({
            "title": title,
            "link": link,
            "summary": summary,
            "image": image,
            "published": published,
            "author": source_name,
            "categories": [t for t in tags if t and not t.isdigit()][:3],
            "source": source_name,
        })
    return out


def parse_swiss(html_text: str) -> list[dict]:
    return _parse_presspage(html_text, "https://newsroom.swiss.com/en/", "SWISS")


def parse_edelweiss(html_text: str) -> list[dict]:
    return _parse_presspage(html_text, "https://newsroom.flyedelweiss.com/en/", "Edelweiss")


def parse_helvetic(html_text: str) -> list[dict]:
    out: list[dict] = []
    blocks = re.findall(r'<div class="teaserBoxContent[^"]*">(.*?)</div>\s*</div>', html_text, re.S)
    for block in blocks:
        link_m = re.search(r'<a href="([^"]+)"', block)
        title_m = re.search(r'<h3 class="teaserBoxTitle">(.*?)</h3>', block, re.S)
        if not link_m or not title_m:
            continue
        href = html_lib.unescape(link_m.group(1)).strip()
        if href.startswith("../"):
            link = "https://www.helvetic.com/en/mediacentre/" + href[3:]
        elif href.startswith("./"):
            link = "https://www.helvetic.com/en/mediacentre/" + href[2:]
        elif href.startswith("/"):
            link = "https://www.helvetic.com" + href
        else:
            link = href
        title = _strip(title_m.group(1), 190)
        spans = re.findall(r'<span class="teaserBoxPrevContent[^"]*">(.*?)</span>', block, re.S)
        summary = _strip(spans[0], 260) if spans else ""
        date_m = re.search(r'(\d{2})\.(\d{2})\.(\d{4})', " ".join(spans[1:]) or block)
        published = ""
        if date_m:
            try:
                published = datetime(
                    int(date_m.group(3)), int(date_m.group(2)), int(date_m.group(1)),
                    tzinfo=timezone.utc,
                ).isoformat().replace("+00:00", "Z")
            except Exception:  # noqa: BLE001
                published = ""
        out.append({
            "title": title,
            "link": link,
            "summary": summary,
            "image": "",
            "published": published,
            "author": "Helvetic",
            "categories": ["Press Release"],
            "source": "Helvetic",
        })
    return out


def parse_chair(html_text: str) -> list[dict]:
    """Chair Airlines media releases (Joomla media card list; links are PDFs)."""
    out: list[dict] = []
    blocks = re.findall(r'<article class="mod-hcsmedia__card">(.*?)</article>', html_text, re.S)
    for block in blocks:
        title_m = re.search(r'<h3 class="mod-hcsmedia__title">(.*?)</h3>', block, re.S)
        link_m = re.search(r'<a class="mod-hcsmedia__link"\s+href="([^"]+)"', block) or re.search(
            r'href="([^"]+)"[^>]*class="mod-hcsmedia__link"', block
        )
        if not title_m:
            continue
        title = _strip(title_m.group(1), 190)
        if not title:
            continue
        href = html_lib.unescape(link_m.group(1)).strip() if link_m else ""
        if href.startswith("/"):
            link = "https://www.chair.ch" + href
        elif href.startswith("http"):
            link = href
        else:
            link = "https://www.chair.ch/en/about-chair/media"
        author = _strip((re.search(r'<span class="mod-hcsmedia__author">(.*?)</span>', block, re.S) or [None, ""])[1], 60)
        date_m = re.search(r'<span class="mod-hcsmedia__date">(\d{2})\.(\d{2})\.(\d{4})</span>', block)
        published = ""
        if date_m:
            try:
                published = datetime(
                    int(date_m.group(3)), int(date_m.group(2)), int(date_m.group(1)),
                    tzinfo=timezone.utc,
                ).isoformat().replace("+00:00", "Z")
            except Exception:  # noqa: BLE001
                published = ""
        is_pdf = link.lower().split("?")[0].endswith(".pdf")
        out.append({
            "title": title,
            "link": link,
            "summary": f"{author or 'Glattbrugg'} \u00b7 Media release" + (" (PDF)" if is_pdf else ""),
            "image": "",
            "published": published,
            "author": "Chair",
            "categories": ["Media Release"],
            "source": "Chair",
        })
    return out


async def refresh(client: httpx.AsyncClient | None = None, force: bool = False) -> list[dict]:
    global _items, _updated_at, _error, _at
    if not force and _items and time.monotonic() - _at < REFRESH_SECONDS:
        return items()
    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(follow_redirects=True)
    try:
        collected: list[dict] = []
        errors: list[str] = []
        for src in SOURCES:
            try:
                res = await client.get(
                    src["url"],
                    headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"},
                    timeout=12.0,
                )
                res.raise_for_status()
                if src["key"] == "swiss":
                    got = parse_swiss(res.text)
                elif src["key"] == "edelweiss":
                    got = parse_edelweiss(res.text)
                elif src["key"] == "chair":
                    got = parse_chair(res.text)
                else:
                    got = parse_helvetic(res.text)
                if not got:
                    errors.append(f"{src['name']}: no items")
                collected.extend(got[:10])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{src['name']}: {type(exc).__name__}: {exc}"[:140])
        if collected:
            def sort_key(item):
                p = str(item.get("published") or "")
                return p or ""
            collected.sort(key=sort_key, reverse=True)
            _items = collected[:30]
            _updated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            _error = "; ".join(errors)[:300]
            _at = time.monotonic()
            return items()
        _error = "; ".join(errors)[:300] or "No news items returned"
        if _items:
            _at = time.monotonic() - REFRESH_SECONDS + 120.0
        return items()
    finally:
        if own_client:
            await client.aclose()




_ALLOWED_ARTICLE_HOSTS = {
    "newsroom.swiss.com",
    "newsroom.flyedelweiss.com",
    "www.helvetic.com",
    "helvetic.com",
    "www.chair.ch",
    "chair.ch",
}


def _article_text(html_text: str) -> list[str]:
    """Extract readable paragraphs from an official newsroom article page."""
    text = re.sub(r"(?is)<(script|style|noscript|svg|nav|header|footer|form)[^>]*>.*?</\1>", " ", html_text)
    out: list[str] = []
    seen: set[str] = set()
    for block in re.findall(r"(?is)<p[^>]*>(.*?)</p>", text):
        para = _strip(block, 2000)
        if len(para) < 30:
            continue
        key = para[:120]
        if key in seen:
            continue
        seen.add(key)
        out.append(para)
        if len(out) >= 28:
            break
    return out


async def fetch_article(url: str) -> dict:
    """Fetch an official newsroom article and return its paragraphs for in-app reading."""
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in _ALLOWED_ARTICLE_HOSTS:
        return {"ok": False, "error": "Only official SWISS, Edelweiss, Helvetic and Chair article links are supported.", "paragraphs": []}
    if parsed.path.lower().endswith(".pdf"):
        # Chair Airlines publishes its media releases as PDF files; those cannot be
        # rendered as in-app article text, so the reader opens the original release.
        return {"ok": False, "url": url, "paragraphs": [],
                "error": "This Chair Airlines media release is a PDF - use \"Open original\" to read it in your PDF viewer."}
    try:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            res = await client.get(
                url,
                headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"},
                timeout=12.0,
            )
            res.raise_for_status()
        paragraphs = _article_text(res.text)
        return {"ok": bool(paragraphs), "url": url, "paragraphs": paragraphs,
                "error": "" if paragraphs else "Could not read the article body."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "url": url, "paragraphs": [], "error": f"{type(exc).__name__}: {exc}"[:160]}


def api_payload() -> dict:
    return {
        "items": items(),
        "sources": source_list(),
        "updated_at": _updated_at or None,
        "error": _error or None,
    }
