"""Resolve track metadata for the in-flight music player.

The desktop player embeds YouTube (Music) and Audiomack.  YouTube's oEmbed
endpoint does not allow browser CORS requests, so the local app resolves track
metadata server-side and the UI merges it into the queue.  Only allow-listed
music hosts are contacted; the user never supplies an arbitrary fetch target.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import string
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx

YOUTUBE_HOSTS = {
    "youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtube-nocookie.com",
    "youtu.be",
}
AUDIOMACK_HOSTS = {"audiomack.com"}
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_IFRAME_SRC_RE = re.compile(r"""<iframe[^>]+src=["']([^"']+)["']""", re.I)
_RESOLVE_TIMEOUT_SEC = 6.0
_USER_AGENT = "SWISSDispatch/1.0 (personal sim dispatch music metadata)"
_SEARCH_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_SEARCH_TIMEOUT_SEC = 8.0
_SEARCH_TTL_SEC = 300.0
_SEARCH_MAX_ENTRIES = 32
_INITIAL_DATA_RE = re.compile(r"var ytInitialData = (\{.+?\});</script>", re.S)
_INITIAL_DATA_ALT_RE = re.compile(r'ytInitialData"\]\s*=\s*(\{.+?\});', re.S)
# Audiomack's public web player signs read-only catalogue calls with these built-in
# web credentials (override with AUDIOMACK_CONSUMER_KEY / AUDIOMACK_CONSUMER_SECRET).
_AUDIOMACK_API_BASE = "https://api.audiomack.com/v1"
_AUDIOMACK_CONSUMER_KEY = "audiomack-web"
_AUDIOMACK_CONSUMER_SECRET = "bd8a07e9f23fbe9d808646b730f89b8e"
# Explicit searches only: small in-memory cache so repeated queries do not refetch providers.
_SEARCH_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


class MusicError(ValueError):
    """Unsupported or malformed music link."""


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _youtube_id(parsed: Any) -> str:
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if _YT_ID_RE.match(candidate or "") else ""
    params = parse_qs(parsed.query)
    candidate = (params.get("v") or [""])[0]
    if not _YT_ID_RE.match(candidate or ""):
        match = re.match(r"^/(?:shorts|embed|live|v)/([A-Za-z0-9_-]{11})(?:[/?]|$)", parsed.path)
        candidate = match.group(1) if match else ""
    return candidate if _YT_ID_RE.match(candidate or "") else ""


def _title_case(value: str) -> str:
    text = unquote(str(value or "")).replace("-", " ").replace("_", " ")
    return " ".join(word[:1].upper() + word[1:] for word in text.split() if word)


def _youtube_track(video_id: str, *, title: str = "YouTube Music track",
                   artist: str = "YouTube Music", thumbnail: str = "",
                   duration: str = "") -> dict[str, Any]:
    return {
        "provider": "youtube",
        "url": f"https://music.youtube.com/watch?v={video_id}",
        "videoId": video_id,
        "embedSrc": "",
        "title": title or "YouTube Music track",
        "artist": artist or "YouTube Music",
        "thumbnail": thumbnail or f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        "duration": duration,
    }


def parse_music_url(raw: str) -> dict[str, Any]:
    """Normalise a YouTube (Music) or Audiomack link into a queue track.

    Accepts regular page links, share links and Audiomack embed URLs/iframe
    snippets.  Raises :class:`MusicError` for anything else.
    """
    text = str(raw or "").strip()
    if not text:
        raise MusicError("Paste a YouTube Music, YouTube or Audiomack link.")
    iframe = _IFRAME_SRC_RE.search(text)
    if iframe:
        text = iframe.group(1).strip()
    if "://" not in text:
        text = "https://" + text
    try:
        parsed = urlparse(text)
    except ValueError as exc:
        raise MusicError("That music link is not valid.") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise MusicError("That music link is not valid.")
    host = _host(text)
    if host in YOUTUBE_HOSTS:
        video_id = _youtube_id(parsed)
        if not video_id:
            raise MusicError("Use a YouTube or YouTube Music song link (watch?v=…, youtu.be/… or /shorts/…).")
        return _youtube_track(video_id)
    if host in AUDIOMACK_HOSTS:
        segments = [segment for segment in parsed.path.split("/") if segment]
        kind = artist = slug = ""
        if len(segments) >= 4 and segments[0].lower() == "embed":
            kind, artist, slug = segments[1].lower(), segments[2], segments[3]
        elif len(segments) >= 3:
            artist, kind, slug = segments[0], segments[1].lower(), segments[2]
        if kind in ("song", "album", "playlist") and artist and slug:
            return {
                "provider": "audiomack",
                "url": f"https://audiomack.com/{artist}/{kind}/{slug}",
                "videoId": "",
                "embedSrc": f"https://audiomack.com/embed/{kind}/{artist}/{slug}",
                "title": _title_case(slug) or "Audiomack track",
                "artist": _title_case(artist) or "Audiomack",
                "thumbnail": "",
            }
        raise MusicError("Use an Audiomack song, album or playlist link.")
    raise MusicError("Unsupported music link. Use YouTube Music, YouTube or Audiomack.")


def resolve(raw: str, *, client: Any = None, timeout: float = _RESOLVE_TIMEOUT_SEC) -> dict[str, Any]:
    """Return the parsed track enriched with oEmbed title/artist/thumbnail.

    Metadata failures are non-fatal: the track keeps its URL-derived fallback
    so playback can still start.
    """
    item = parse_music_url(raw)
    if item["provider"] == "youtube":
        endpoint = "https://www.youtube.com/oembed"
        params = {"url": item["url"], "format": "json"}
    else:
        endpoint = "https://audiomack.com/oembed"
        params = {"url": item["url"], "format": "json"}
    try:
        if client is not None:
            response = client.get(endpoint, params=params, timeout=timeout, follow_redirects=True)
        else:
            response = httpx.get(
                endpoint,
                params=params,
                timeout=timeout,
                follow_redirects=True,
                headers={"User-Agent": _USER_AGENT},
            )
        response.raise_for_status()
        data = response.json()
    except Exception:  # noqa: BLE001 - metadata must never block playback
        return item
    if isinstance(data, dict):
        title = str(data.get("title") or "").strip()
        artist = str(data.get("author_name") or "").strip()
        thumbnail = str(data.get("thumbnail_url") or "").strip()
        if title:
            item["title"] = title
        if artist:
            item["artist"] = artist
        if thumbnail:
            item["thumbnail"] = thumbnail
    return item


def _runs_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if not isinstance(value, dict):
        return ""
    if value.get("simpleText"):
        return str(value["simpleText"]).strip()
    runs = value.get("runs")
    if isinstance(runs, list):
        return "".join(str(run.get("text") or "") for run in runs if isinstance(run, dict)).strip()
    return ""


def _search_video_renderers(value: Any, out: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        renderer = value.get("videoRenderer")
        if isinstance(renderer, dict):
            out.append(renderer)
        for child in value.values():
            _search_video_renderers(child, out)
    elif isinstance(value, list):
        for child in value:
            _search_video_renderers(child, out)


def _extract_search_results(data: Any, limit: int = 8) -> list[dict[str, Any]]:
    renderers: list[dict[str, Any]] = []
    _search_video_renderers(data, renderers)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for video in renderers:
        video_id = str(video.get("videoId") or "")
        if not _YT_ID_RE.match(video_id) or video_id in seen:
            continue
        title = _runs_text(video.get("title")) or "YouTube Music track"
        artist = _runs_text(video.get("ownerText")) or _runs_text(video.get("longBylineText")) or "YouTube"
        duration = _runs_text(video.get("lengthText"))
        navigation = video.get("navigationEndpoint") if isinstance(video.get("navigationEndpoint"), dict) else {}
        if "reelWatchEndpoint" in navigation:
            continue
        web_url = ((navigation.get("commandMetadata") or {}).get("webCommandMetadata") or {}).get("url") or ""
        if str(web_url).startswith("/shorts/"):
            continue
        # Live/upcoming entries have no length; keep search results to playable songs.
        if not duration:
            continue
        thumbnails = (video.get("thumbnail") or {}).get("thumbnails") or []
        thumbnail = ""
        if isinstance(thumbnails, list) and thumbnails:
            thumbnail = str((thumbnails[-1] or {}).get("url") or "")
        results.append(_youtube_track(
            video_id, title=title, artist=artist, thumbnail=thumbnail, duration=duration,
        ))
        seen.add(video_id)
        if len(results) >= limit:
            break
    return results


def search_youtube(query: str, *, client: Any = None, limit: int = 8,
                   timeout: float = _SEARCH_TIMEOUT_SEC) -> list[dict[str, Any]]:
    """Search YouTube Music (via YouTube's public results page) for playable songs.

    This is deliberately on-demand only, with a small TTL cache, so idle app CPU
    and network use stay untouched.  Search results are normalized to the same
    track shape as :func:`parse_music_url`.
    """
    clean = " ".join(str(query or "").split())
    if len(clean) < 2:
        raise MusicError("Type at least 2 characters to search for a song.")
    if len(clean) > 100:
        clean = clean[:100]
    key = clean.lower()
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(key)
    if cached and now - cached[0] < _SEARCH_TTL_SEC:
        return [dict(item) for item in cached[1]]
    params = {"search_query": clean, "hl": "en", "gl": "US"}
    headers = {"User-Agent": _SEARCH_USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    try:
        if client is not None:
            response = client.get(
                "https://www.youtube.com/results", params=params, headers=headers,
                timeout=timeout, follow_redirects=True,
            )
        else:
            response = httpx.get(
                "https://www.youtube.com/results", params=params, headers=headers,
                timeout=timeout, follow_redirects=True,
            )
        response.raise_for_status()
        html = response.text
    except Exception as exc:  # noqa: BLE001 - network failure surfaced as a friendly error
        if cached:
            return [dict(item) for item in cached[1]]
        raise MusicError("Could not search YouTube right now. Check your internet connection and try again.") from exc
    match = _INITIAL_DATA_RE.search(html) or _INITIAL_DATA_ALT_RE.search(html)
    if not match:
        if cached:
            return [dict(item) for item in cached[1]]
        raise MusicError("YouTube search returned an unexpected page. Please try again.")
    try:
        data = json.loads(match.group(1))
    except (TypeError, ValueError) as exc:
        if cached:
            return [dict(item) for item in cached[1]]
        raise MusicError("YouTube search returned an unexpected page. Please try again.") from exc
    results = _extract_search_results(data, limit=max(1, min(int(limit or 8), 12)))
    _SEARCH_CACHE[key] = (time.monotonic(), results)
    if len(_SEARCH_CACHE) > _SEARCH_MAX_ENTRIES:
        oldest = sorted(_SEARCH_CACHE, key=lambda k: _SEARCH_CACHE[k][0])[:len(_SEARCH_CACHE) - _SEARCH_MAX_ENTRIES]
        for old_key in oldest:
            _SEARCH_CACHE.pop(old_key, None)
    return [dict(item) for item in results]


def _oauth_encode(value: Any) -> str:
    return quote(str(value), safe="~")


def _audiomack_signed_params(params: dict[str, str]) -> dict[str, str]:
    consumer_key = (os.getenv("AUDIOMACK_CONSUMER_KEY") or "").strip() or _AUDIOMACK_CONSUMER_KEY
    consumer_secret = (os.getenv("AUDIOMACK_CONSUMER_SECRET") or "").strip() or _AUDIOMACK_CONSUMER_SECRET
    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(32)),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": str(int(time.time())),
        "oauth_version": "1.0",
    }
    all_params = {**params, **oauth}
    normalized = "&".join(
        f"{_oauth_encode(key)}={_oauth_encode(value)}"
        for key, value in sorted(all_params.items(), key=lambda kv: (_oauth_encode(kv[0]), _oauth_encode(kv[1])))
    )
    base_url = f"{_AUDIOMACK_API_BASE}/search"
    base_string = f"GET&{_oauth_encode(base_url)}&{_oauth_encode(normalized)}"
    signing_key = f"{_oauth_encode(consumer_secret)}&"
    signature = base64.b64encode(
        hmac.new(signing_key.encode("utf-8"), base_string.encode("utf-8"), hashlib.sha1).digest(),
    ).decode("ascii")
    return {**all_params, "oauth_signature": signature}


def _format_duration(value: Any) -> str:
    raw = str(value or "").strip()
    if ":" in raw:
        return raw
    try:
        total = max(0, int(float(raw)))
    except (TypeError, ValueError):
        return ""
    if not total:
        return ""
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def _extract_audiomack_results(data: Any, limit: int = 8) -> list[dict[str, Any]]:
    items = data if isinstance(data, list) else (data.get("results") if isinstance(data, dict) else [])
    if not isinstance(items, list):
        return []
    results: list[dict[str, Any]] = []
    seen_embed: set[str] = set()
    seen_song: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("type") or "song").lower() != "song":
            continue
        uploader = item.get("uploader") if isinstance(item.get("uploader"), dict) else {}
        uploader_slug = str(
            uploader.get("url_slug") or uploader.get("slug") or item.get("uploader_slug") or ""
        ).strip().strip("/")
        slug = str(item.get("url_slug") or item.get("slug") or "").strip().strip("/")
        title = html.unescape(str(item.get("title") or "")).strip()
        artist = html.unescape(str(item.get("artist") or uploader.get("name") or "")).strip()
        if not uploader_slug or not slug or not title:
            continue
        embed_src = f"https://audiomack.com/embed/song/{uploader_slug}/{slug}"
        embed_key = embed_src.lower()
        song_key = re.sub(r"[^a-z0-9]+", "", f"{title}|{artist}".lower())
        # Audiomack often returns the same upload from many reposters; keep the first hit only.
        if embed_key in seen_embed or (song_key and song_key in seen_song):
            continue
        seen_embed.add(embed_key)
        if song_key:
            seen_song.add(song_key)
        results.append({
            "provider": "audiomack",
            "url": f"https://audiomack.com/{uploader_slug}/song/{slug}",
            "videoId": "",
            "embedSrc": embed_src,
            "title": title,
            "artist": artist or _title_case(uploader_slug) or "Audiomack",
            "thumbnail": str(item.get("image") or item.get("image_base") or "").strip(),
            "duration": _format_duration(item.get("duration")),
            "resolved": True,
        })
        if len(results) >= limit:
            break
    return results


def search_audiomack(query: str, *, client: Any = None, limit: int = 8,
                     timeout: float = _SEARCH_TIMEOUT_SEC) -> list[dict[str, Any]]:
    """Search Audiomack songs through its public web API (OAuth 1.0a signed, read-only)."""
    clean = " ".join(str(query or "").split())
    if len(clean) < 2:
        raise MusicError("Type at least 2 characters to search for a song.")
    if len(clean) > 100:
        clean = clean[:100]
    key = f"audiomack:{clean.lower()}"
    now = time.monotonic()
    cached = _SEARCH_CACHE.get(key)
    if cached and now - cached[0] < _SEARCH_TTL_SEC:
        return [dict(item) for item in cached[1]]
    # Fetch a few extra rows because reposts/duplicates are filtered out below.
    params = _audiomack_signed_params({
        "q": clean, "show": "songs", "sort": "relevance", "limit": "20",
    })
    headers = {"User-Agent": _SEARCH_USER_AGENT, "Accept": "application/json"}
    try:
        if client is not None:
            response = client.get(
                f"{_AUDIOMACK_API_BASE}/search", params=params, headers=headers,
                timeout=timeout, follow_redirects=True,
            )
        else:
            response = httpx.get(
                f"{_AUDIOMACK_API_BASE}/search", params=params, headers=headers,
                timeout=timeout, follow_redirects=True,
            )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:  # noqa: BLE001 - network failure surfaced as a friendly error
        if cached:
            return [dict(item) for item in cached[1]]
        raise MusicError("Could not search Audiomack right now. Check your internet connection and try again.") from exc
    results = _extract_audiomack_results(data, limit=max(1, min(int(limit or 8), 12)))
    _SEARCH_CACHE[key] = (time.monotonic(), results)
    if len(_SEARCH_CACHE) > _SEARCH_MAX_ENTRIES:
        oldest = sorted(_SEARCH_CACHE, key=lambda k: _SEARCH_CACHE[k][0])[:len(_SEARCH_CACHE) - _SEARCH_MAX_ENTRIES]
        for old_key in oldest:
            _SEARCH_CACHE.pop(old_key, None)
    return [dict(item) for item in results]


def search_all(query: str, *, limit: int = 10, timeout: float = _SEARCH_TIMEOUT_SEC,
               youtube_client: Any = None, audiomack_client: Any = None) -> list[dict[str, Any]]:
    """Search YouTube Music and Audiomack together, interleaving the two catalogues."""
    clean = " ".join(str(query or "").split())
    if len(clean) < 2:
        raise MusicError("Type at least 2 characters to search for a song.")
    if len(clean) > 100:
        clean = clean[:100]

    def _run_youtube() -> list[dict[str, Any]]:
        if youtube_client is not None:
            return search_youtube(clean, client=youtube_client, limit=limit, timeout=timeout)
        return search_youtube(clean, limit=limit, timeout=timeout)

    def _run_audiomack() -> list[dict[str, Any]]:
        if audiomack_client is not None:
            return search_audiomack(clean, client=audiomack_client, limit=limit, timeout=timeout)
        return search_audiomack(clean, limit=limit, timeout=timeout)

    youtube_results: list[dict[str, Any]] = []
    audiomack_results: list[dict[str, Any]] = []
    errors: list[str] = []
    # One short-lived worker pair per explicit search keeps both catalogues responsive together.
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="music-search") as pool:
        futures = [("youtube", pool.submit(_run_youtube)), ("audiomack", pool.submit(_run_audiomack))]
        for name, future in futures:
            try:
                found = future.result()
                if name == "youtube":
                    youtube_results = found
                else:
                    audiomack_results = found
            except Exception as exc:  # noqa: BLE001 - one catalogue failing should not hide the other
                errors.append(str(exc))
    if not youtube_results and not audiomack_results and errors:
        raise MusicError(errors[0])
    combined: list[dict[str, Any]] = []
    index = 0
    while len(combined) < limit and (index < len(youtube_results) or index < len(audiomack_results)):
        if index < len(youtube_results):
            combined.append(youtube_results[index])
        if len(combined) < limit and index < len(audiomack_results):
            combined.append(audiomack_results[index])
        index += 1
    return combined
