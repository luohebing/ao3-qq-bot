from __future__ import annotations

import asyncio
import html
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from curl_cffi.requests import AsyncSession, RequestsError

try:
    from pixivpy_async import AppPixivAPI, PixivClient
except ImportError:  # pragma: no cover - public-only mode remains usable
    AppPixivAPI = None  # type: ignore[assignment,misc]
    PixivClient = None  # type: ignore[assignment,misc]


logger = logging.getLogger(__name__)


class PixivError(RuntimeError):
    pass


def _clean_pixiv_caption(value: object) -> str:
    """Convert Pixiv HTML captions to bounded, readable plain text.

    App-API and web Ajax return slightly different fields, but both can carry
    raw ``<br>``/anchor markup. Keeping only anchor text prevents URLs and
    query strings from being fed into the local translation model.
    """
    text = html.unescape(str(value or ""))
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<a\b[^>]*>(.*?)</a\s*>", r" \1 ", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _pixiv_word_count(item: dict) -> int:
    """Read Pixiv's novel character count across API/web field variants."""
    for key in ("text_length", "word_count", "wordCount", "total_word_count", "character_count", "length"):
        value = item.get(key)
        if value not in (None, ""):
            try:
                return max(0, int(value))
            except (TypeError, ValueError):
                continue
    # Some wrappers nest the novel payload under ``novel``.
    nested = item.get("novel")
    if isinstance(nested, dict) and nested is not item:
        return _pixiv_word_count(nested)
    return 0


@dataclass(slots=True)
class PixivNovelData:
    novel_id: str
    title: str
    author: str
    url: str
    published_at: datetime | None = None
    word_count: int = 0
    tags: list[str] | None = None
    caption: str = ""
    cover_url: str = ""


class PixivCollector:
    """Read Pixiv novel metadata with optional persistent App-API login.

    The web Ajax endpoints are retained for public data and cover downloads.
    When a refresh token is available, PixivPy-Async's authenticated App API is
    preferred for search/detail requests, which is the path that can return
    login-gated novels (including R18 visibility allowed by the account).
    ``pixiv_auth.json`` stores only the rotated refresh token and expiry
    metadata; access tokens stay in memory and are never logged.
    """

    def __init__(
        self,
        proxy_url: str,
        cache_dir: Path,
        auth_file: Path | None = None,
        refresh_token: str | None = None,
    ) -> None:
        self.proxy_url = proxy_url
        self.cache_dir = cache_dir
        self.auth_file = auth_file or cache_dir.parent / "pixiv_auth.json"
        self._configured_refresh_token = (refresh_token or "").strip() or None
        self._refresh_token: str | None = None
        self._access_token: str | None = None
        self._expires_at = 0.0
        self._user_id: int | None = None
        self._auth_error = ""
        self._authenticated = False
        self._auth_lock = asyncio.Lock()
        self._api_transport = None
        self._api = None
        self.client = self._new_client()

    def _new_client(self) -> AsyncSession:
        return AsyncSession(proxy=self.proxy_url, impersonate="chrome", timeout=35)

    async def close(self) -> None:
        await self.client.close()
        if self._api_transport is not None:
            await self._api_transport.close()
            self._api_transport = None

    async def start(self) -> None:
        """Load a persisted credential and refresh the App-API session."""
        self._load_auth_file()
        if self._refresh_token:
            await self._ensure_authenticated(force=True)

    async def login_interactive(self) -> bool:
        """Run PixivPy's PKCE browser flow and persist the resulting token."""
        if AppPixivAPI is None or PixivClient is None:
            self._auth_error = "pixivpy-async is not installed"
            return False
        async with self._auth_lock:
            if self._api is None:
                self._api_transport = PixivClient(proxy=self.proxy_url, timeout=35)
                self._api = AppPixivAPI(client=self._api_transport.start())
            try:
                result = await self._api.login_web()
                response = result.get("response", {}) if isinstance(result, dict) else {}
                self._access_token = str(response.get("access_token") or "") or None
                self._refresh_token = str(response.get("refresh_token") or "") or None
                self._user_id = int(response.get("user", {}).get("id")) if response.get("user", {}).get("id") else None
                expires_in = int(response.get("expires_in") or 3600)
                self._expires_at = time.time() + max(60, expires_in)
                self._authenticated = bool(self._access_token and self._refresh_token)
                self._auth_error = ""
                self._save_auth_file()
                return self._authenticated
            except Exception as exc:
                self._auth_error = str(exc)
                self._authenticated = False
                logger.warning("Pixiv interactive login failed: %s", exc)
                return False

    @property
    def authenticated(self) -> bool:
        return self._authenticated and bool(self._access_token)

    def auth_status(self) -> dict[str, object]:
        return {
            "configured": bool(self._refresh_token),
            "authenticated": self.authenticated,
            "user_id": self._user_id,
            "expires_at": self._expires_at or None,
            "error": self._auth_error,
        }

    def _load_auth_file(self) -> None:
        token = self._configured_refresh_token
        try:
            payload = json.loads(self.auth_file.read_text(encoding="utf-8"))
            if isinstance(payload, dict) and payload.get("refresh_token"):
                # A token persisted after rotation is preferred to the initial
                # .env value, so restarts keep using the current credential.
                token = str(payload["refresh_token"]).strip()
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            pass
        self._refresh_token = token or None

    def _save_auth_file(self) -> None:
        if not self._refresh_token:
            return
        self.auth_file.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "refresh_token": self._refresh_token,
            "expires_at": self._expires_at,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        temporary = self.auth_file.with_suffix(self.auth_file.suffix + ".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(self.auth_file)
        try:
            self.auth_file.chmod(0o600)
        except OSError:
            # Windows ACLs, rather than POSIX mode bits, control access here.
            pass

    async def _ensure_authenticated(self, force: bool = False) -> bool:
        if not self._refresh_token or AppPixivAPI is None or PixivClient is None:
            return False
        if not force and self.authenticated and time.time() < self._expires_at - 60:
            return True
        async with self._auth_lock:
            if not force and self.authenticated and time.time() < self._expires_at - 60:
                return True
            if self._api is None:
                self._api_transport = PixivClient(proxy=self.proxy_url, timeout=35)
                self._api = AppPixivAPI(client=self._api_transport.start())
            try:
                result = await self._api.login(refresh_token=self._refresh_token)
                response = result.get("response", {}) if isinstance(result, dict) else {}
                self._access_token = str(response.get("access_token") or "") or None
                self._refresh_token = str(response.get("refresh_token") or self._refresh_token)
                self._user_id = int(response.get("user", {}).get("id")) if response.get("user", {}).get("id") else None
                expires_in = int(response.get("expires_in") or 3600)
                self._expires_at = time.time() + max(60, expires_in)
                self._authenticated = bool(self._access_token)
                self._auth_error = ""
                self._save_auth_file()
                logger.info("Pixiv App-API login succeeded (user id %s)", self._user_id or "unknown")
                return self._authenticated
            except Exception as exc:
                self._authenticated = False
                self._access_token = None
                self._auth_error = str(exc)
                logger.warning("Pixiv App-API login failed: %s", exc)
                return False

    async def reset_connection_pool(self) -> None:
        old_client = self.client
        self.client = self._new_client()
        await old_client.close()

    def _headers(self) -> dict[str, str]:
        # App-API bearer tokens are intentionally not sent to the web Ajax or
        # image-CDN hosts.  Authenticated requests use PixivPy-Async's own
        # app-api client, keeping the credential scoped to that host.
        return {
            "Referer": "https://www.pixiv.net/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

    async def search_tag(self, tag: str) -> list[PixivNovelData]:
        if await self._ensure_authenticated():
            try:
                novels = await self._search_tag_api(tag)
                if novels:
                    return novels
            except Exception as exc:
                logger.warning("Authenticated Pixiv novel search failed; falling back to web: %s", exc)
        try:
            url = "https://www.pixiv.net/ajax/search/novels/" + quote(tag, safe="")
            result = await self._json_get(
                url,
                params={
                    "word": tag,
                    "order": "date_d",
                    "mode": "all",
                    "s_mode": "s_tag_full",
                    "type": "all",
                    "lang": "zh",
                },
                headers=self._headers(),
            )
            if result.get("error"):
                raise PixivError(str(result.get("message") or "Pixiv returned an error"))
            novels = [self._from_web(item) for item in result["body"]["novel"]["data"]]
            # Keep exact tag semantics even if Pixiv changes its search behaviour.
            wanted = tag.casefold()
            return [item for item in novels if wanted in {value.casefold() for value in item.tags or []}]
        except PixivError:
            raise
        except Exception as exc:
            raise PixivError(f"Pixiv tag search failed: {exc}") from exc

    async def detail(self, novel_id: str) -> PixivNovelData:
        if await self._ensure_authenticated():
            try:
                return await self._detail_api(novel_id)
            except Exception as exc:
                logger.warning("Authenticated Pixiv novel detail failed; falling back to web: %s", exc)
        try:
            result = await self._json_get(
                f"https://www.pixiv.net/ajax/novel/{novel_id}", headers=self._headers()
            )
            if result.get("error"):
                raise PixivError(str(result.get("message") or "Pixiv returned an error"))
            return self._from_web(result["body"])
        except PixivError:
            raise
        except Exception as exc:
            raise PixivError(f"Pixiv novel detail failed: {exc}") from exc

    async def _search_tag_api(self, tag: str) -> list[PixivNovelData]:
        if self._api is None:
            return []
        result = await self._api.search_novel(
            word=tag,
            search_target="partial_match_for_tags",
            sort="date_desc",
            merge_plain_keyword_results="false",
            include_translated_tag_results="false",
        )
        items = result.get("novels", []) if isinstance(result, dict) else []
        wanted = tag.casefold()
        novels = [self._from_api(item) for item in items if isinstance(item, dict)]
        return [item for item in novels if wanted in {value.casefold() for value in item.tags or []}]

    async def _detail_api(self, novel_id: str) -> PixivNovelData:
        if self._api is None:
            raise PixivError("Pixiv App API is not initialized")
        result = await self._api.novel_detail(int(novel_id))
        item = result.get("novel", result) if isinstance(result, dict) else {}
        if not isinstance(item, dict) or not item.get("id"):
            raise PixivError("Pixiv App API returned no novel detail")
        return self._from_api(item)

    async def _json_get(self, url: str, **kwargs: object) -> dict:
        last_error: PixivError | None = None
        for attempt, delay_seconds in enumerate((0, 2, 6)):
            if delay_seconds:
                import asyncio
                await asyncio.sleep(delay_seconds)
            if attempt:
                await self.reset_connection_pool()
            try:
                response = await self.client.get(url, **kwargs)
                if response.status_code in {408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525}:
                    last_error = PixivError(f"HTTP {response.status_code}")
                    continue
                if response.status_code != 200:
                    raise PixivError(f"HTTP {response.status_code}")
                return response.json()
            except RequestsError as exc:
                last_error = PixivError(f"request failed for {url}: {exc}")
        assert last_error is not None
        raise last_error

    @staticmethod
    def _from_web(item: dict) -> PixivNovelData:
        caption = _clean_pixiv_caption(item.get("description", item.get("caption", "")))
        raw_date = item.get("createDate", item.get("create_date"))
        try:
            published_at = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00")) if raw_date else None
        except ValueError:
            published_at = None
        raw_tags = item.get("tags", []) or []
        tags = [str(value.get("tag", value.get("name", ""))) if isinstance(value, dict) else str(value) for value in raw_tags]
        return PixivNovelData(
            novel_id=str(item["id"]),
            title=str(item.get("title", "Untitled novel")),
            author=str(item.get("userName", item.get("user", {}).get("name", ""))),
            url=f"https://www.pixiv.net/novel/show.php?id={item['id']}",
            published_at=published_at,
            word_count=_pixiv_word_count(item),
            tags=[value for value in tags if value],
            caption=caption,
            cover_url=str(
                item.get("url", item.get("coverUrl", item.get("image_urls", {}).get("medium", ""))) or ""
            ),
        )

    @staticmethod
    def _from_api(item: dict) -> PixivNovelData:
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        raw_date = item.get("create_date", item.get("createDate"))
        try:
            published_at = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00")) if raw_date else None
        except ValueError:
            published_at = None
        raw_tags = item.get("tags", []) or []
        tags = [
            str(value.get("name", value.get("tag", ""))) if isinstance(value, dict) else str(value)
            for value in raw_tags
        ]
        image_urls = item.get("image_urls") if isinstance(item.get("image_urls"), dict) else {}
        return PixivNovelData(
            novel_id=str(item["id"]),
            title=str(item.get("title", "Untitled novel")),
            author=str(user.get("name", item.get("userName", ""))),
            url=f"https://www.pixiv.net/novel/show.php?id={item['id']}",
            published_at=published_at,
            word_count=_pixiv_word_count(item),
            tags=[value for value in tags if value],
            caption=_clean_pixiv_caption(item.get("caption", item.get("description", ""))),
            cover_url=str(item.get("cover_url", item.get("coverUrl", image_urls.get("medium", ""))) or ""),
        )

    async def cache_cover(self, novel: PixivNovelData) -> Path | None:
        if not novel.cover_url:
            return None
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(novel.cover_url.split("?", 1)[0]).suffix or ".jpg"
        target = self.cache_dir / f"{novel.novel_id}{suffix}"
        if target.exists():
            return target
        try:
            response = await self.client.get(novel.cover_url, headers=self._headers(), timeout=30)
            if response.status_code != 200:
                return None
            target.write_bytes(response.content)
            return target
        except Exception:
            return None

    def cleanup_cache(self, days: int) -> None:
        if not self.cache_dir.exists():
            return
        cutoff = datetime.now().timestamp() - days * 86400
        for path in self.cache_dir.iterdir():
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
