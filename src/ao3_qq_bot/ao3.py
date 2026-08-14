from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup
from curl_cffi.requests import AsyncSession, RequestsError


class AO3Error(RuntimeError):
    pass


AO3_HOSTS = frozenset({"archiveofourown.org", "www.archiveofourown.org"})


@dataclass(slots=True)
class WorkData:
    work_id: str
    title: str
    url: str
    authors: str = ""
    published_at: datetime | None = None
    updated_at: datetime | None = None
    chapters_current: int = 0
    chapters_total: str = "?"
    word_count: int = 0
    complete: bool = False
    rating: str = ""
    warnings: str = ""
    categories: list[str] = field(default_factory=list)
    fandoms: list[str] = field(default_factory=list)
    relationships: list[str] = field(default_factory=list)
    characters: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    language: str = ""
    summary: str = ""


def atom_feed_url(tag_url: str) -> str:
    """Return the saved initial value; the canonical feed is discovered from AO3.

    AO3 canonical Atom feeds use an internal numeric tag ID (for example,
    ``/tags/46806625/feed.atom``), which cannot be reliably reconstructed from
    a human-readable tag slug.
    """
    _validate_ao3_url(tag_url)
    return tag_url.rstrip("/")


def _validate_ao3_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in AO3_HOSTS:
        raise AO3Error("AO3 URL must use HTTPS and an allowed archiveofourown.org host")


def discover_feed_url_from_html(tag_url: str, html: str) -> str:
    """Extract AO3's canonical Atom Feed URL without guessing a tag ID."""
    _validate_ao3_url(tag_url)
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.select("link[type='application/atom+xml'][href]"):
        feed_url = urljoin(tag_url, str(link["href"]))
        _validate_ao3_url(feed_url)
        if urlparse(feed_url).path.endswith("/feed.atom"):
            return feed_url
    raise AO3Error("AO3 tag page did not provide a canonical Atom feed link")


def parse_work_id(url: str) -> str | None:
    match = re.search(r"/works/(\d+)", url)
    return match.group(1) if match else None


def normalize_work_url(url: str) -> tuple[str, str]:
    """Validate a public AO3 work URL and return its ID and canonical URL."""
    _validate_ao3_url(url)
    work_id = parse_work_id(urlparse(url).path)
    if not work_id:
        raise AO3Error("AO3 work URL must contain /works/<numeric ID>")
    return work_id, f"https://archiveofourown.org/works/{work_id}"


def parse_ao3_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


class AO3Collector:
    """AO3-only HTTP client. `trust_env=False` prevents accidental global proxies."""

    response_cache_seconds = 30

    def __init__(self, proxy_url: str) -> None:
        # AO3 may challenge Python's default TLS stack while accepting ordinary
        # libcurl clients through the same proxy. This stays unauthenticated and
        # does not execute JavaScript or reuse browser cookies.
        self.proxy_url = proxy_url
        self.client = self._new_client()
        self._response_cache: dict[str, tuple[float, str]] = {}
        self._inflight: dict[str, asyncio.Task[str]] = {}
        self._cache_lock = asyncio.Lock()

    def _new_client(self) -> AsyncSession:
        return AsyncSession(
            proxy=self.proxy_url,
            timeout=35,
            headers={"User-Agent": "AO3-QQ-Bot/0.1 (respectful polling)"},
        )

    async def close(self) -> None:
        for task in self._inflight.values():
            task.cancel()
        self._inflight.clear()
        await self.client.close()

    async def reset_connection_pool(self) -> None:
        """Drop persistent CONNECT tunnels after Mihomo switches its node."""
        old_client = self.client
        self.client = self._new_client()
        self._response_cache.clear()
        await old_client.close()

    async def _get(self, url: str) -> str:
        """Fetch public AO3 HTML once per URL for concurrent/nearby checks."""
        now = asyncio.get_running_loop().time()
        async with self._cache_lock:
            cached = self._response_cache.get(url)
            if cached and cached[0] > now:
                return cached[1]
            task = self._inflight.get(url)
            if task is None:
                task = asyncio.create_task(self._fetch(url), name="ao3-http-fetch")
                self._inflight[url] = task
        try:
            text = await task
        finally:
            if task.done():
                async with self._cache_lock:
                    if self._inflight.get(url) is task:
                        self._inflight.pop(url, None)
        async with self._cache_lock:
            self._response_cache[url] = (
                asyncio.get_running_loop().time() + self.response_cache_seconds,
                text,
            )
        return text

    async def _fetch(self, url: str) -> str:
        retryable_statuses = {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525}
        last_error: AO3Error | None = None
        for delay_seconds in (0, 3, 9):
            if delay_seconds:
                await asyncio.sleep(delay_seconds)
            try:
                response = await self.client.get(url, allow_redirects=True)
                if response.status_code in retryable_statuses:
                    last_error = AO3Error(f"HTTP {response.status_code} for {url}")
                    continue
                if response.status_code == 403 and "shields are up" in response.text.lower():
                    raise AO3Error(
                        "AO3 returned its browser-only anti-bot challenge; "
                        "this bot will not bypass JavaScript or cookie checks"
                    )
                if response.status_code >= 400:
                    raise AO3Error(f"HTTP {response.status_code} for {url}")
                return response.text
            except RequestsError as exc:
                last_error = AO3Error(
                    f"request failed for {url}: {exc.__class__.__name__}: {exc}"
                )
        assert last_error is not None
        raise last_error

    async def feed(self, feed_url: str) -> list[WorkData]:
        parsed = feedparser.parse(await self._get(feed_url))
        if getattr(parsed, "bozo", False) and not parsed.entries:
            raise AO3Error(f"Atom feed parse failure: {getattr(parsed, 'bozo_exception', 'unknown')}")
        works: list[WorkData] = []
        for entry in parsed.entries:
            url = entry.get("link", "")
            work_id = parse_work_id(url)
            if not work_id:
                continue
            works.append(
                WorkData(
                    work_id=work_id,
                    title=entry.get("title", "Untitled"),
                    url=url,
                    authors=", ".join(author.get("name", "") for author in entry.get("authors", [])),
                    published_at=parse_ao3_date(entry.get("published")),
                    updated_at=parse_ao3_date(entry.get("updated")),
                )
            )
        return works

    async def discover_feed_url(self, tag_url: str) -> str:
        """Discover the numeric canonical Atom feed endpoint from a tag page."""
        if urlparse(tag_url).path.endswith("/feed.atom"):
            _validate_ao3_url(tag_url)
            return tag_url
        return discover_feed_url_from_html(tag_url, await self._get(tag_url))

    async def optional_feed_url(self, tag_url: str) -> str | None:
        """Return no feed for tags where AO3 does not publish an Atom endpoint."""
        try:
            return await self.discover_feed_url(tag_url)
        except AO3Error as exc:
            if "did not provide a canonical Atom feed link" in str(exc):
                return None
            raise

    async def tag_works(
        self, tag_url: str, pages: int = 1, sort_column: str = "revised_at"
    ) -> list[WorkData]:
        """Read bounded AO3 tag pages in the requested source order."""
        if sort_column not in {"revised_at", "created_at"}:
            raise ValueError("unsupported AO3 tag sort column")
        all_works: dict[str, WorkData] = {}
        for page in range(1, pages + 1):
            separator = "&" if "?" in tag_url else "?"
            html = await self._get(
                f"{tag_url}{separator}page={page}&work_search%5Bsort_column%5D={sort_column}"
            )
            soup = BeautifulSoup(html, "html.parser")
            for node in soup.select("li.work"):
                link = node.select_one("h4.heading a[href*='/works/']")
                if not link:
                    continue
                url = urljoin("https://archiveofourown.org", str(link.get("href")))
                work_id = parse_work_id(url)
                if not work_id:
                    continue
                chapters = node.select_one("dl.stats dd.chapters")
                current, _, total = chapters.get_text(" ", strip=True).partition("/") if chapters else ("0", "", "?")
                words = node.select_one("dl.stats dd.words")
                updated = node.select_one("p.datetime")
                all_works[work_id] = WorkData(
                    work_id=work_id,
                    title=link.get_text(" ", strip=True),
                    url=url,
                    authors=", ".join(a.get_text(" ", strip=True) for a in node.select("h4.heading a[rel='author']")),
                    chapters_current=int(re.sub(r"\D", "", current) or 0),
                    chapters_total=total.strip() or "?",
                    word_count=int(re.sub(r"\D", "", words.get_text() if words else "") or 0),
                    complete="complete-yes" in (node.get("class") or []),
                    updated_at=parse_ao3_date(updated.get("title") if updated else None),
                )
            await asyncio.sleep(0.2)
        return list(all_works.values())

    async def details(self, work: WorkData) -> WorkData:
        soup = BeautifulSoup(await self._get(work.url), "html.parser")
        title = self._text(soup, "h2.title.heading")
        if title:
            work.title = title
        authors = [author.get_text(" ", strip=True) for author in soup.select("h3.byline a[rel='author']")]
        if authors:
            work.authors = ", ".join(authors)
        work.rating = self._text(soup, "dd.rating")
        work.warnings = self._text(soup, "dd.warning")
        work.categories = [tag.get_text(" ", strip=True) for tag in soup.select("dd.category.tags a")]
        work.fandoms = [tag.get_text(" ", strip=True) for tag in soup.select("dd.fandom.tags a")]
        work.relationships = [tag.get_text(" ", strip=True) for tag in soup.select("dd.relationship.tags a")]
        work.characters = [tag.get_text(" ", strip=True) for tag in soup.select("dd.character.tags a")]
        work.tags = [tag.get_text(" ", strip=True) for tag in soup.select("dd.freeform.tags a")]
        work.language = self._text(soup, "dd.language")
        chapters = self._text(soup, "dl.stats dd.chapters")
        current, _, total = chapters.partition("/")
        work.chapters_current = int(re.sub(r"\D", "", current) or 0)
        work.chapters_total = total.strip() or "?"
        work.word_count = int(re.sub(r"\D", "", self._text(soup, "dl.stats dd.words")) or 0)
        work.complete = "complete" in self._text(soup, "dd.status").lower()
        # AO3 puts the `summary` class on the wrapping module, not normally on
        # the blockquote itself.
        work.summary = self._text(soup, ".summary blockquote.userstuff")
        return work

    @staticmethod
    def _text(soup: BeautifulSoup, selector: str) -> str:
        node = soup.select_one(selector)
        return node.get_text(" ", strip=True) if node else ""
