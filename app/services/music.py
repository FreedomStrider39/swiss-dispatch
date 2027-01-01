"""Resolve track metadata for the in-flight music player.

The desktop player embeds YouTube (Music) and Audiomack.  YouTube's oEmbed
endpoint does not allow browser CORS requests, so the local app resolves track
metadata server-side and the UI merges it into the queue.  Only allow-listed
music hosts are contacted; the user never supplies an arbitrary fetch target.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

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
        return {
            "provider": "youtube",
            "url": f"https://music.youtube.com/watch?v={video_id}",
            "videoId": video_id,
            "embedSrc": "",
            "title": "YouTube Music track",
            "artist": "YouTube Music",
            "thumbnail": f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg",
        }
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
