from __future__ import annotations

import json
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


class _FakeSearchClient:
    def __init__(self, html="", status=200):
        self.html = html
        self.status = status
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if self.status >= 400:
            raise RuntimeError(f"HTTP {self.status}")
        response = _FakeResponse({}, self.status)
        response.text = self.html
        return response


def _search_page():
    def video(video_id, title, owner, duration="3:34", shorts=False):
        nav = {"commandMetadata": {"webCommandMetadata": {"url": f"/shorts/{video_id}" if shorts else f"/watch?v={video_id}"}}}
        if shorts:
            nav["reelWatchEndpoint"] = {"videoId": video_id}
        return {"videoRenderer": {
            "videoId": video_id,
            "title": {"runs": [{"text": title}]},
            "ownerText": {"runs": [{"text": owner}]},
            "lengthText": {"simpleText": duration},
            "navigationEndpoint": nav,
            "thumbnail": {"thumbnails": [{"url": "https://i.ytimg.com/vi/x/low.jpg"}, {"url": "https://i.ytimg.com/vi/x/hq.jpg"}]},
        }}
    data = {"contents": {"twoColumnSearchResultsRenderer": {"primaryContents": {"sectionListRenderer": {"contents": [
        {"itemSectionRenderer": {"contents": [
            video("dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley"),
            video("shortshort1", "A Short", "Channel", shorts=True),
            video("liveLive123", "Live Now", "News", duration=""),  # live: no length
            video("M7lc1UVf-VE", "Embedded Player Demo", "Google for Developers", duration="22:23"),
        ]}},
    ]}}}}}
    return f"<html><script>var ytInitialData = {json.dumps(data)};</script></html>"


def test_search_youtube_extracts_songs_skips_shorts_and_live_and_caches():
    music._SEARCH_CACHE.clear()
    fake = _FakeSearchClient(_search_page())
    results = music.search_youtube("rick astley", client=fake, limit=5)
    assert [r["videoId"] for r in results] == ["dQw4w9WgXcQ", "M7lc1UVf-VE"]
    assert results[0]["provider"] == "youtube"
    assert results[0]["title"] == "Never Gonna Give You Up" and results[0]["artist"] == "Rick Astley"
    assert results[0]["duration"] == "3:34"
    assert results[0]["thumbnail"].endswith("/hq.jpg")
    url, kwargs = fake.calls[0]
    assert url == "https://www.youtube.com/results" and kwargs["params"]["search_query"] == "rick astley"
    # Second identical query is served from the short TTL cache without another network hit.
    again = music.search_youtube("  Rick   Astley ", client=_FakeSearchClient("", status=500))
    assert [r["videoId"] for r in again] == ["dQw4w9WgXcQ", "M7lc1UVf-VE"]
    # A stale cached result is still a usable fallback when the network fails later.
    music._SEARCH_CACHE["rick astley"] = (0.0, results)
    assert len(music.search_youtube("rick astley", client=_FakeSearchClient("", status=500))) == 2


@pytest.mark.parametrize("query", ["", "a", "   "])
def test_search_youtube_rejects_short_queries(query):
    with pytest.raises(music.MusicError):
        music.search_youtube(query, client=_FakeSearchClient(""))


def test_search_youtube_reports_unexpected_page():
    music._SEARCH_CACHE.clear()
    with pytest.raises(music.MusicError):
        music.search_youtube("coldplay yellow", client=_FakeSearchClient("<html>nothing here</html>"))
    music._SEARCH_CACHE.clear()
    with pytest.raises(music.MusicError):
        music.search_youtube("coldplay yellow", client=_FakeSearchClient("", status=503))


def test_music_search_endpoint(monkeypatch):
    monkeypatch.setattr(music, "search_youtube", lambda q: [{
        "provider": "youtube", "url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
        "videoId": "dQw4w9WgXcQ", "embedSrc": "", "title": "Never Gonna Give You Up",
        "artist": "Rick Astley", "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hq.jpg", "duration": "3:34",
    }])
    with TestClient(app) as client:
        res = client.get("/api/music/search", params={"q": "  rick   astley "})
        assert res.status_code == 200
        body = res.json()
        assert body["query"] == "rick astley"
        assert body["results"][0]["videoId"] == "dQw4w9WgXcQ" and body["results"][0]["duration"] == "3:34"

    def _bad(q):
        raise music.MusicError("Type at least 2 characters to search for a song.")

    monkeypatch.setattr(music, "search_youtube", _bad)
    with TestClient(app) as client:
        res = client.get("/api/music/search", params={"q": "a"})
        assert res.status_code == 400 and "2 characters" in res.json()["detail"]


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
                   'id="music-add-form"', 'id="music-url-input"', 'id="music-queue"',
                   'id="music-search-section"', 'id="music-search-results"', 'id="music-search-close"',
                   'placeholder="Search songs or paste a link"', 'id="music-ic-plus"',
                   'id="music-fav-toggle"', 'id="music-ic-heart"', 'id="music-ic-heart-o"',
                   'id="music-library"', 'data-music-tab="queue"', 'data-music-tab="favorites"',
                   'id="music-tab-queue-count"', 'id="music-tab-favorites-count"',
                   'id="music-favorites"', 'id="music-favorites-section"'):
        assert needed in root, needed
    # Search, library tabs and lists stay hidden until there is something to show.
    assert 'id="music-search-section" class="music-search-section" hidden' in root
    assert 'id="music-library" class="music-library" hidden' in root
    assert 'id="music-favorites-section" class="music-queue-section" hidden' in root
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
        ".music-search-section {",
        ".music-search-results { max-height: 192px; }",
        ".music-tabs {",
        ".music-tab.active {",
        ".music-row-heart {",
        ".music-heart.is-fav .ic-heart-on { display: block; }",
        ".music-fav-btn.is-fav {",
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
        "/api/music/search?q=",
        "function musicLooksLikeLink(text)",
        "function musicRunSearch(query)",
        "function musicAddSearchResult(index)",
        "function musicUpdateAddButton()",
        "function musicSearchHtml()",
        "if (!musicLooksLikeLink(raw)) {",
        "data-music-search-result",
        "function musicHeartIcons()",
        "function musicIsFavorite(track)",
        "function musicToggleFavorite(track)",
        "function musicEffectiveTab()",
        "function musicPlayFavorite(index)",
        "function musicStoredTrack(track)",
        "const favorites = MUSIC_STATE.favorites.map(musicStoredTrack);",
        "data-music-favorite-scope",
        "data-music-favorite-current",
        "data-music-favorite-pick",
        "data-music-tab",
        "favorites: []",
        "data-music-action",
        "ev.composedPath",
        "path.includes(root)",
    ):
        assert needle in music_js, needle
    # Search only fires on submit (no search-as-you-type timers).
    assert "addEventListener('input', musicRunSearch)" not in music_js
    assert "addEventListener('input', musicUpdateAddButton)" in music_js
    # No blind page-wide interval: progress updates only while the panel is open, playing and
    # the app is not in reduced mode; 1 s tick keeps timer wake-ups low.
    assert "setInterval(musicUpdateProgress, 1000)" in music_js
    assert "!uiSuspended()" in music_js and "clearInterval(MUSIC_STATE.progressTimer)" in music_js
    assert "musicUpdateProgressTimer();" in js.split("function syncSuspendedUi() {", 1)[1].split("}", 1)[0]
    # The pill's central button opens the Audiomack embed (its native player owns play/pause).
    assert "if (track.provider === 'audiomack')" in music_js
    assert "Open Audiomack player" in js
