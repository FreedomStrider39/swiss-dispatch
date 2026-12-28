from pathlib import Path

from app.services import news, simbrief, zurich_board
from app.swiss_fleet import AIRLINES, ALL_FLEET, CHAIR_FLEET, CHAIR_FLEET_REGS


def test_chair_airline_is_part_of_the_fleet_with_iata_icao_and_callsign():
    chair = next(a for a in AIRLINES if a["icao"] == "CSW")
    assert chair["iata"] == "CS" and chair["name"] == "Chair Airlines"
    assert chair["callsign"] == "EIGER" and chair["home_base"] == "LSZH"
    assert chair["fleet"] is CHAIR_FLEET
    assert CHAIR_FLEET_REGS == ("HB-JOJ", "HB-JOK", "HB-JOP", "HB-JOS", "HB-JOO")
    regs = {row[1] for row in ALL_FLEET if row[0] == "CSW"}
    assert regs == {"HB-JOJ", "HB-JOK", "HB-JOP", "HB-JOS", "HB-JOO"}
    by_reg = {row[1]: row for row in ALL_FLEET if row[0] == "CSW"}
    assert by_reg["HB-JOJ"][2:4] == ("A319", "Airbus A319-112")
    assert by_reg["HB-JOK"][2:4] == ("A320", "Airbus A320-214")
    assert all(row[5] == "medium" for row in ALL_FLEET if row[0] == "CSW")


def test_chair_flight_numbers_normalize_and_are_suggested():
    assert simbrief.normalize_flight_number("CS444") == "CS444"
    assert simbrief.normalize_flight_number("CSW444") == "CS444"
    assert simbrief.normalize_flight_number("Chair 444") == "CS444"
    assert simbrief.normalize_flight_number("EIGER631") == "CS631"
    # Parsing / alias tables include Chair.
    assert zurich_board.CARRIER_ALIASES["CSW"] == "CS" and zurich_board.CARRIER_ALIASES["EIGER"] == "CS"
    assert zurich_board.CARRIER_DISPLAY["CS"] == "Chair"
    assert "CS" in zurich_board.CARRIER_CODES and "chair" in zurich_board.CARRIER_NAME_HINTS
    assert zurich_board._canonical_carrier({"airline": "Chair Airlines"}) == "CS"
    assert zurich_board._lookup_code("CSW444") == ("CS", "444")
    assert zurich_board._lookup_code("CS444") == ("CS", "444")
    assert zurich_board._lookup_code("EIGER444") == ("CS", "444")


def test_chair_news_parser_and_source():
    html = """
    <div class="mod-hcsmedia">
      <article class="mod-hcsmedia__card">
        <h3 class="mod-hcsmedia__title">Chair Airlines launches new flights to London</h3>
        <div class="mod-hcsmedia__footer">
          <div class="mod-hcsmedia__byline">
            <span class="mod-hcsmedia__author">Glattbrugg</span>
            <span class="mod-hcsmedia__date">14.11.2026</span>
          </div>
          <a class="mod-hcsmedia__link" href="/images/media/14-nov-26-pr-london-en.pdf" target="_blank" rel="noopener noreferrer"></a>
        </div>
      </article>
      <article class="mod-hcsmedia__card">
        <h3 class="mod-hcsmedia__title">Chair Airlines expands flight offering over the festive season</h3>
        <span class="mod-hcsmedia__author">Glattbrugg</span>
        <span class="mod-hcsmedia__date">16.07.2026</span>
        <a class="mod-hcsmedia__link" href="https://www.chair.ch/images/media/example.pdf"></a>
      </article>
    </div>
    """
    items = news.parse_chair(html)
    assert len(items) == 2
    assert items[0]["title"] == "Chair Airlines launches new flights to London"
    assert items[0]["link"] == "https://www.chair.ch/images/media/14-nov-26-pr-london-en.pdf"
    assert items[0]["published"] == "2026-11-14T00:00:00Z"
    assert items[0]["source"] == "Chair" and items[0]["categories"] == ["Media Release"]
    assert items[1]["published"] == "2026-07-16T00:00:00Z"
    assert items[1]["link"] == "https://www.chair.ch/images/media/example.pdf"
    assert any(s["key"] == "chair" and s["url"] == "https://www.chair.ch/en/about-chair/media" for s in news.source_list())
    assert "www.chair.ch" in news._ALLOWED_ARTICLE_HOSTS


def test_chair_pdf_release_is_not_fetched_as_article_text():
    import asyncio
    res = asyncio.run(news.fetch_article("https://www.chair.ch/images/media/14-nov-26-pr-london-en.pdf"))
    assert res["ok"] is False and res["paragraphs"] == [] and "PDF" in res["error"]


def test_chair_branding_logos_on_desktop_and_website():
    docs = Path("docs/index.html").read_text(encoding="utf-8")
    assert docs.count("assets/airline-chair.svg") == 2
    assert Path("docs/assets/airline-chair.svg").exists() and Path("app/static/airline-chair.svg").exists()
    assert "Edelweiss, Helvetic and Chair fleet" in docs
    assert "Chair Airlines." in docs
    js = Path("app/static/app.js").read_text(encoding="utf-8")
    assert "CSW: { src: '/static/airline-chair.svg', name: 'Chair' }" in js
    assert "const GROUP_AIRLINES = ['SWR', 'EDW', 'OAW', 'CSW'];" in js
    assert "['CS', 'Chair']" in js
    assert "{ key: 'chair', name: 'Chair', source: 'Chair' }" in js
    assert "if (key === 'chair') return /chair\\.ch/.test(link);" in js
    mob = Path("docs/mobile/app.js").read_text(encoding="utf-8")
    assert "{ key: 'chair', name: 'Chair', source: 'Chair' }" in mob
    assert "if (key === 'chair') return /chair\\.ch/.test(link);" in mob
    assert "Edelweiss, Helvetic and Chair newsrooms" in mob
    assert ".fleet-airline.airline-csw .airline-dot" in Path("app/static/style.css").read_text(encoding="utf-8")
    seed_py = Path("app/seed.py").read_text(encoding="utf-8")
    assert 'FLEET_SEED_VERSION = "4"' in seed_py
