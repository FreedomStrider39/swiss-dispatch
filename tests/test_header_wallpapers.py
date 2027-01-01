from pathlib import Path


def test_fixed_page_header_wallpapers_for_flights_zrh_and_fleet():
    html = Path("app/static/index.html").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    # Three fixed header photos, baked into the app (no setting, no uploads).
    assert html.count("page-wallpaper wallpaper-") == 3
    rotation = html.split('id="tab-rotation"')[1].split('id="tab-myflight"')[0]
    assert '<header class="page-wallpaper wallpaper-flights">' in rotation
    assert "<h1>Flights</h1>" in rotation
    assert 'class="fleet-header page-wallpaper wallpaper-fleet"' in html
    fleet_head = html.split('class="fleet-header page-wallpaper wallpaper-fleet"', 1)[1].split("</header>", 1)[0]
    assert "<h1 id=\"fleet-title\">Fleet</h1>" in fleet_head
    # Fleet header shows only the big title and actions: no eyebrow line and no fleet-count subtitle.
    assert "page-eyebrow" not in fleet_head and "SWISS · Fleet" not in fleet_head
    assert "fleet-count" not in fleet_head
    zrh = html.split('id="tab-zrhboard"')[1].split('id="tab-flightplan"')[0]
    assert 'class="today-head board-head page-wallpaper wallpaper-zrh"' in zrh
    assert "header-fleet.jpg" not in zrh and "header-flights.jpg" not in zrh
    # CSS: dark readable overlay, white titles, per-page images and dark-aware controls.
    for rule in (
        ".page-wallpaper::before",
        'background-image: url("/static/header-flights.jpg")',
        'background-image: url("/static/header-zrh.jpg")',
        'background-image: url("/static/header-fleet.jpg")',
        "background-position: center 62%",
        "min-height: clamp(200px, 18.5vw, 270px)",
        "min-height: clamp(176px, 16vw, 236px)",
        "background-size: cover",
        "color: #ffffff !important",
        ".wallpaper-zrh .zrh-carrier-filter.active",
        ".wallpaper-fleet .btn.ghost",
        "min-height: clamp(190px, 17vw, 240px)",
        ".wallpaper-fleet h1",
        "font-size: clamp(46px, 5.8vw, 72px)",
        ".wallpaper-fleet {\n  background-image: url(\"/static/header-fleet.jpg\");\n  background-position: center 62%;",
    ):
        assert rule in css, rule
    bad = [f for f in ("app/static/index.html", "app/static/style.css") if "\ufffd" in Path(f).read_text(encoding="utf-8")]
    assert not bad
    # The three images are present in the packaged static folder.
    for name, minimum in (("header-flights.jpg", 60_000), ("header-zrh.jpg", 120_000), ("header-fleet.jpg", 120_000)):
        data = (Path("app/static") / name).read_bytes()
        assert data[:2] == b"\xff\xd8" and len(data) > minimum, name
