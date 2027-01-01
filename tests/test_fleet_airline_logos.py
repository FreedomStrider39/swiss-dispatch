from pathlib import Path


def test_fleet_airline_sections_use_brand_logos_instead_of_words():
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    css = Path("app/static/style.css").read_text(encoding="utf-8")
    fleet = js.split("function renderFleet() {", 1)[1].split("function fmtRemaining", 1)[0]
    # Known airlines (SWISS, Edelweiss, Helvetic, Chair) render their logo in the section header.
    assert "const airlineLogo = AIRLINE_LOGOS[String(al.icao || '').toUpperCase()];" in fleet
    assert (
        "? `<span class=\"fleet-airline-logo\"><img src=\"${esc(airlineLogo.src)}\" "
        "alt=\"${esc(airlineLogo.name)}\" /></span>`"
    ) in fleet
    # The old dot + worded heading survives only as the fallback for unlisted airlines.
    assert ": `<span class=\"airline-dot\" aria-hidden=\"true\"></span>" in fleet
    assert fleet.index("fleet-airline-logo") < fleet.index("airline-dot")
    # Every mapped logo is shipped, and the heading logo plaque stays readable in dark and light.
    for name in ("swiss-logo-official.svg", "airline-edelweiss.svg", "airline-helvetic.svg", "airline-chair.svg"):
        assert Path("app/static", name).exists(), name
    for rule in (
        ".fleet-airline-logo {",
        "height: 42px;",
        "background: #fff;",
        ".fleet-airline-logo img { display: block; height: 26px; width: auto; max-width: 230px; object-fit: contain; }",
    ):
        assert rule in css, rule
