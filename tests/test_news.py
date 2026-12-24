from app.services import news


def test_swiss_and_edelweiss_newsroom_parser():
    html = """
    <ul>
      <li class="pp-newsreel-slider-item">
        <div style="background-image:url(https://content.example/a.jpg)"></div>
        <a href="https://newsroom.swiss.com/en/story-one/" class="pp-newsreel-slider-link">
          <h2 class="pp-newsreel-slider-heading">Story One</h2>
        </a>
        <div class="pp-newsreel-slider-date-day">18</div>
        <div class="pp-newsreel-slider-date-month">December</div>
        <div class="pp-newsreel-slider-date-year">2026</div>
        <span class="pp_release_time">18:17</span>
        <div class="pp-newsreel-slider-intro">Summary of story one.</div>
      </li>
    </ul>
    """
    items = news.parse_swiss(html)
    assert len(items) == 1
    assert items[0]["title"] == "Story One"
    assert items[0]["link"] == "https://newsroom.swiss.com/en/story-one/"
    assert items[0]["image"] == "https://content.example/a.jpg"
    assert items[0]["published"] == "2026-12-18T18:17:00Z"
    assert items[0]["source"] == "SWISS"


def test_helvetic_news_parser():
    html = """
    <div class="teaserBoxContent boxStyle">
      <a href="../mediarelease/288">
        <h3 class="teaserBoxTitle">Helvetic Fleet Grows</h3>
        <span class="teaserBoxPrevContent serifStyle">Order for more E195-E2 aircraft.</span>
        <span class="teaserBoxPrevContent serifStyle">Media Release, 17.11.2025</span>
      </a>
    </div>
    </div>
    """
    items = news.parse_helvetic(html)
    assert len(items) == 1
    assert items[0]["title"] == "Helvetic Fleet Grows"
    assert items[0]["link"] == "https://www.helvetic.com/en/mediacentre/mediarelease/288"
    assert items[0]["published"] == "2025-11-17T00:00:00Z"
    assert items[0]["source"] == "Helvetic"


def test_news_article_text_extraction_strips_chrome_and_short_blocks():
    html = """
    <html><head><script>var x = 1;</script><style>.x{}</style></head>
    <body>
      <nav><p>Navigation paragraph that should not appear in the article text.</p></nav>
      <p>Short</p>
      <p>The first real paragraph of the press release with enough characters to keep.</p>
      <p>The first real paragraph of the press release with enough characters to keep.</p>
      <p>Second paragraph explaining the new route and schedule in detail for readers.</p>
    </body></html>
    """
    paragraphs = news._article_text(html)
    assert len(paragraphs) == 2
    assert paragraphs[0].startswith("The first real paragraph")
    assert paragraphs[1].startswith("Second paragraph")


def test_news_article_endpoint_rejects_external_hosts():
    import asyncio

    result = asyncio.run(news.fetch_article("https://evil.example/story"))
    assert result["ok"] is False
    assert result["paragraphs"] == []
