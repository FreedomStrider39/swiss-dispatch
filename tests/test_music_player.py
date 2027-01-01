from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services import music


class _FakeResponse:
    def __init__(self, payload=None, status=200):
        self._payload = payload
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class _FakeClient:
    def __init__(self, payload=None, status=200):
        self.payload = payload
        self.status = status
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return _FakeResponse(self.payload, self.status)


def test_parse_youtube_music_variants():
    for link in (
        "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=RDAMVMdQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://youtu.be/dQw4w9WgXcQ?si=abc",
        "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        "https://www.youtube.com/embed/dQw4w9WgXcQ?enablejsapi=1",
        "music.youtube.com/watch?v=dQw4w9WgXcQ",
    ):
        item = music.parse_music_url(link)
        assert item["provider"] == "youtube"
        assert item["videoId"] == "dQw4w9WgXcQ"
        assert item["url"] == "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
        assert item["thumbnail"] == "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg"


def test_parse_audiomack_page_and_embed_links():
    for link in (
        "https://audiomack.com/famous-dex/song/annoyed",
        "https://www.audiomack.com/famous-dex/song/annoyed?utm_source=x",
        "https://audiomack.com/embed/song/famous-dex/annoyed",
        '<iframe src="https://audiomack.com/embed/song/famous-dex/annoyed" scrolling="no"></iframe>',
    ):
        item = music.parse_music_url(link)
        assert item["provider"] == "audiomack"
        assert item["url"] == "https://audiomack.com/famous-dex/song/annoyed"
        assert item["embedSrc"] == "https://audiomack.com/embed/song/famous-dex/annoyed"
        assert item["title"] == "Annoyed" and item["artist"] == "Famous Dex"
    album = music.parse_music_url("https://audiomack.com/shy-glizzy/album/fully-loaded")
    assert album["embedSrc"] == "https://audiomack.com/embed/album/shy-glizzy/fully-loaded"
    assert album["title"] == "Fully Loaded"


@pytest.mark.parametrize("link", [
    "",
    "https://example.com/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com/playlist?list=PL123",
    "https://www.youtube.com/watch?v=short",
    "https://audiomack.com/famous-dex",
    "javascript:alert(1)",
])
def test_parse_music_url_rejects_unsupported_links(link):
    with pytest.raises(music.MusicError):
        music.parse_music_url(link)


def test_resolve_youtube_uses_oembed_and_keeps_fallback_on_failure():
    fake = _FakeClient({"title": "Never Gonna Give You Up", "author_name": "Rick Astley",
                        "thumbnail_url": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg"})
    item = music.resolve("https://music.youtube.com/watch?v=dQw4w9WgXcQ", client=fake)
    endpoint, kwargs = fake.calls[0]
    assert endpoint == "https://www.youtube.com/oembed"
    assert kwargs["params"]["url"] == "https://music.youtube.com/watch?v=dQw4w9WgXcQ"
    assert item["title"] == "Never Gonna Give You Up" and item["artist"] == "Rick Astley"
    assert item["thumbnail"].endswith("/hqdefault.jpg")
    failed = music.resolve("https://youtu.be/dQw4w9WgXcQ", client=_FakeClient(status=503))
    assert failed["title"] == "YouTube Music track" and failed["videoId"] == "dQw4w9WgXcQ"


def test_resolve_audiomack_uses_oembed_and_keeps_artist_from_url():
    fake = _FakeClient({"title": "Annoyed", "description": "", "provider_name": "Audiomack"})
    item = music.resolve("https://audiomack.com/famous-dex/song/annoyed", client=fake)
    endpoint, kwargs = fake.calls[0]
    assert endpoint == "https://audiomack.com/oembed"
    assert kwargs["params"]["url"] == "https://audiomack.com/famous-dex/song/annoyed"
    assert item["title"] == "Annoyed" and item["artist"] == "Famous Dex"
    assert item["embedSrc"] == "https://audiomack.com/embed/song/famous-dex/annoyed"


def test_music_resolve_endpoint(monkeypatch):
    monkeypatch.setattr(music, "resolve", lambda url: {
        "provider": "youtube", "url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
        "videoId": "dQw4w9WgXcQ", "embedSrc": "", "title": "Resolved Song",
        "artist": "Resolved Artist", "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg",
    })
    with TestClient(app) as client:
        res = client.get("/api/music/resolve", params={"url": "https://youtu.be/dQw4w9WgXcQ"})
        assert res.status_code == 200
        assert res.json()["title"] == "Resolved Song" and res.json()["provider"] == "youtube"

    def _bad(url):
        raise music.MusicError("Unsupported music link.")

    monkeypatch.setattr(music, "resolve", _bad)
    with TestClient(app) as client:
        res = client.get("/api/music/resolve", params={"url": "https://example.com"})
        assert res.status_code == 400 and "Unsupported" in res.json()["detail"]


def test_music_player_markup_has_bubble_pill_and_global_panel():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    root = html.split('id="music-player"', 1)[1].split('id="filing-error-modal"', 1)[0]
    # Global overlay outside the tab panels (so it stays alive over every page) and before modals.
    assert html.index('id="music-player"') > html.index("</footer>")
    assert html.index('id="music-player"') < html.index('id="filing-error-modal"')
    assert 'data-mode="bubble"' in root and 'id="music-fab"' in root
    assert 'id="music-pill"' in root and 'class="music-pill-marquee"' in root
    assert root.count('class="music-pill-text"') == 2  # duplicated text for the seamless marquee
    for needed in ('data-music-action="prev"', 'data-music-action="toggle"', 'data-music-action="next"',
                   'id="music-minimize"', 'id="music-yt-host"', 'id="music-am-host"',
                   'id="music-add-form"', 'id="music-url-input"', 'id="music-queue"'):
        assert needed in root, needed
    # YouTube's API is loaded lazily by the player code, never on initial page load.
    assert "youtube.com/iframe_api" not in html
    # Fixed overlay with three visual states and a CSS-only scrolling title/artist marquee.
    for rule in (
        ".music-player {",
        "z-index: 70;",
        ".music-player [hidden] { display: none !important; }",
        '.music-player[data-mode="bubble"] .music-fab { display: inline-flex; }',
        '.music-player[data-mode="pill"] .music-pill { display: flex; }',
        ".music-player.is-expanded .music-panel { visibility: visible; opacity: 1; pointer-events: auto; transform: none; }",
        "@keyframes music-marquee",
        "translateX(calc(-50% - 14px))",
        "prefers-reduced-motion: reduce",
        "animation-duration: var(--music-marquee-duration, 12s) !important;",
    ):
        assert rule in css, rule
    # The panel is hidden with visibility (not display:none) so audio keeps playing in the pill.
    panel_css = css.split(".music-panel {", 1)[1].split("}", 1)[0]
    assert "visibility: hidden;" in panel_css and "display: none" not in panel_css


def test_music_player_javascript_supports_youtube_music_audiomack_and_restore():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    music_js = js.split("/* ---------- In-flight music player", 1)[1].split("async function init() {", 1)[0]
    assert "initMusicPlayer();" in js.split("async function init() {", 1)[1]
    for needle in (
        "function parseMusicLink(rawInput)",
        "music.youtube.com",
        "youtu.be",
        "audiomack.com",
        "function musicUpdateMarquee()",
        "function musicSetExpanded(expanded, focusAfter = true)",
        "function musicTogglePlay()",
        "function musicRemoveAt(index)",
        "swiss_dispatch_music_v1",
        "https://www.youtube.com/iframe_api",
        "autoplay=1",
        "?autoplay=1",
        "/api/music/resolve?url=",
        "data-music-action",
        "ev.composedPath",
        "path.includes(root)",
    ):
        assert needle in music_js, needle
    # No blind page-wide interval: progress updates only while the panel is open, playing and
    # the app is not in reduced mode; 1 s tick keeps timer wake-ups low.
    assert "setInterval(musicUpdateProgress, 1000)" in music_js
    assert "!uiSuspended()" in music_js and "clearInterval(MUSIC_STATE.progressTimer)" in music_js
    assert "musicUpdateProgressTimer();" in js.split("function syncSuspendedUi() {", 1)[1].split("}", 1)[0]
    # The pill's central button opens the Audiomack embed (its native player owns play/pause).
    assert "if (track.provider === 'audiomack')" in music_js
    assert "Open Audiomack player" in js
