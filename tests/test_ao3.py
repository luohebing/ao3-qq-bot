from bs4 import BeautifulSoup

import asyncio

import pytest

from ao3_qq_bot.ao3 import AO3Collector, AO3Error, atom_feed_url, discover_feed_url_from_html, normalize_work_url, parse_work_id


def test_feed_url_and_work_id() -> None:
    tag_url = "https://archiveofourown.org/tags/Test/works"
    assert atom_feed_url(tag_url) == tag_url
    assert parse_work_id("https://archiveofourown.org/works/12345/chapters/9") == "12345"


def test_canonical_feed_url_is_discovered_from_tag_page() -> None:
    html = '<link rel="alternate" type="application/atom+xml" href="/tags/46806625/feed.atom">'
    assert discover_feed_url_from_html("https://archiveofourown.org/tags/Test/works", html) == (
        "https://archiveofourown.org/tags/46806625/feed.atom"
    )


def test_work_url_is_normalized() -> None:
    assert normalize_work_url("https://archiveofourown.org/works/12345/chapters/9") == (
        "12345",
        "https://archiveofourown.org/works/12345",
    )


def test_summary_selector_matches_ao3_summary_module() -> None:
    soup = BeautifulSoup(
        '<div class="summary module"><blockquote class="userstuff"><p>Summary text</p></blockquote></div>',
        "html.parser",
    )
    assert AO3Collector._text(soup, ".summary blockquote.userstuff") == "Summary text"


def test_feed_discovery_rejects_tag_without_atom_link() -> None:
    with pytest.raises(AO3Error, match="canonical Atom"):
        discover_feed_url_from_html("https://archiveofourown.org/tags/Test/works", "<html></html>")


def test_collector_reuses_a_recent_response() -> None:
    async def scenario() -> None:
        collector = AO3Collector("http://127.0.0.1:1")
        calls = 0

        async def fake_fetch(_: str) -> str:
            nonlocal calls
            calls += 1
            return "response"

        collector._fetch = fake_fetch  # type: ignore[method-assign]
        assert await collector._get("https://archiveofourown.org/test") == "response"
        assert await collector._get("https://archiveofourown.org/test") == "response"
        assert calls == 1
        await collector.close()

    asyncio.run(scenario())
