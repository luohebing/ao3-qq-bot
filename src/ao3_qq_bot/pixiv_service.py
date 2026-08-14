from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable

from sqlalchemy import select

from .database import Database, utcnow
from .models import GroupService, PixivNotification, PixivNovel, PixivSubscription
from .pixiv import PixivCollector, PixivError, PixivNovelData
from .render import CardRenderer

logger = logging.getLogger(__name__)
NO_NEW_WORK_REPORT_INTERVAL_SECONDS = 720 * 60
Send = Callable[[str, list[tuple[str, Path | None]]], Awaitable[None]]
Translate = Callable[[str, str], Awaitable[str]]
TranslateMany = Callable[[str, list[str], list[str] | None], Awaitable[list[str]]]


class PixivSubscriptionService:
    def __init__(self, db: Database, collector: PixivCollector, send: Send, interval: int, cache_days: int, renderer: CardRenderer, show_cover: Callable[[str], bool], translate: Translate, translate_many: TranslateMany) -> None:
        self.db, self.collector, self.send = db, collector, send
        self.interval, self.cache_days = interval, cache_days
        self.renderer = renderer
        self.show_cover = show_cover
        self.translate = translate
        self.translate_many = translate_many

    async def run_due(self) -> None:
        with self.db.session() as session:
            rows = list(session.scalars(select(PixivSubscription).where(
                PixivSubscription.enabled.is_(True),
                PixivSubscription.qq_group_id.in_(select(GroupService.qq_group_id).where(GroupService.enabled.is_(True))),
            )))
        due = [row for row in rows if not row.last_check_at or self._due(row.last_check_at, row.check_interval)]
        if due:
            await self.check_many(due)

    def _due(self, last: datetime, interval: int) -> bool:
        if last.tzinfo is None:
            last = last.replace(tzinfo=UTC)
        return utcnow() - last >= timedelta(seconds=interval)

    async def check_many(self, rows: list[PixivSubscription]) -> list[str]:
        failures: list[str] = []
        pending: dict[tuple[str, str], tuple[PixivNovelData, list[tuple[str, str]]]] = {}
        no_new_reports: dict[str, list[tuple[str, str]]] = {}
        for row in rows:
            try:
                novels = await self.collector.search_tag(row.tag)
                is_initial = not row.initialized
                new_count = 0
                with self.db.session() as session:
                    sub = session.get(PixivSubscription, row.id)
                    if not sub or not sub.enabled:
                        continue
                    known_rows = {
                        item.pixiv_novel_id: item
                        for item in session.scalars(select(PixivNovel).where(PixivNovel.subscription_id == row.id))
                    }
                    for novel in novels:
                        existing_row = known_rows.get(novel.novel_id)
                        existing = existing_row is not None
                        if not existing:
                            session.add(PixivNovel(
                                subscription_id=row.id, pixiv_novel_id=novel.novel_id, title=novel.title,
                                author=novel.author, url=novel.url, published_at=novel.published_at,
                                word_count=novel.word_count, tags_json=json.dumps(novel.tags or [], ensure_ascii=False),
                                caption=novel.caption, cover_url=novel.cover_url, first_seen_at=utcnow(),
                            ))
                        elif existing_row and novel.word_count and not existing_row.word_count:
                            # Older records were created before the App API's
                            # ``text_length`` field was parsed. Backfill them
                            # on the next check without changing notification
                            # history.
                            existing_row.word_count = novel.word_count
                        if not is_initial and not existing:
                            new_count += 1
                            key = (sub.qq_group_id, novel.novel_id)
                            if key not in pending:
                                pending[key] = (novel, [])
                            pending[key][1].append((f"{sub.name} (#{sub.tag})", sub.message_mode))
                    sub.initialized, sub.last_check_at = True, utcnow()
                    if (
                        not is_initial
                        and new_count == 0
                        and sub.check_interval >= NO_NEW_WORK_REPORT_INTERVAL_SECONDS
                    ):
                        no_new_reports.setdefault(sub.qq_group_id, []).append(
                            (
                                f"【Pixiv 监听报告｜订阅：{sub.name}】"
                                "本次检查未发现新作品，喵。",
                                sub.message_mode,
                            )
                        )
            except PixivError as exc:
                self.db.record_error("pixiv", str(exc))
                failures.append(str(exc))
        grouped: dict[str, list[tuple[PixivNovelData, list[tuple[str, str]]]]] = {}
        for (group_id, novel_id), (novel, sources) in pending.items():
            with self.db.session() as session:
                duplicate = session.scalar(select(PixivNotification.id).where(
                    PixivNotification.qq_group_id == group_id, PixivNotification.pixiv_novel_id == novel_id
                ))
                if duplicate:
                    continue
                session.add(PixivNotification(qq_group_id=group_id, pixiv_novel_id=novel_id, sent_at=utcnow()))
            grouped.setdefault(group_id, []).append((novel, sources))
        for group_id, items in grouped.items():
            message_items = []
            try:
                translations = await self.translate_many(
                    group_id,
                    [self.translation_source(novel) for novel, _ in items],
                    [novel.novel_id for novel, _ in items],
                )
            except Exception:
                logger.exception("Pixiv batch translation failed; sending original text")
                translations = [""] * len(items)
            for (novel, sources), translated in zip(items, translations, strict=False):
                text = self.format_message(novel, [source for source, _ in sources])
                if translated:
                    text = f"{text}\n{translated}"
                cover = await self.collector.cache_cover(novel) if self.show_cover(group_id) else None
                image_mode = any(mode == "image" for _, mode in sources)
                message_items.append(("", self.renderer.render(text, cover)) if image_mode else (text, cover))
            await self.send(group_id, message_items)
        for group_id, reports in no_new_reports.items():
            report_items = [
                ("", self.renderer.render(text)) if mode == "image" else (text, None)
                for text, mode in reports
            ]
            await self.send(group_id, report_items)
        self.collector.cleanup_cache(self.cache_days)
        self.renderer.cleanup()
        return failures

    async def preview(self, url_or_id: str) -> tuple[PixivNovelData, Path | None]:
        novel_id = url_or_id.rsplit("=", 1)[-1].rsplit("/", 1)[-1]
        if not novel_id.isdigit():
            raise ValueError("Please provide a Pixiv novel URL or numeric novel ID.")
        novel = await self.collector.detail(novel_id)
        return novel, await self.collector.cache_cover(novel)

    async def recent_novels(self, group_id: str, name: str, limit: int) -> list[PixivNovelData]:
        """Read Pixiv's current tag-search result without using local history."""
        with self.db.session() as session:
            subscription = session.scalar(select(PixivSubscription).where(PixivSubscription.qq_group_id == group_id, PixivSubscription.name == name))
            if not subscription:
                return []
            tag = subscription.tag
        return (await self.collector.search_tag(tag))[:limit]

    @staticmethod
    def stored_to_data(novel: PixivNovel) -> PixivNovelData:
        try:
            tags = json.loads(novel.tags_json)
        except json.JSONDecodeError:
            tags = []
        return PixivNovelData(novel_id=novel.pixiv_novel_id, title=novel.title, author=novel.author, url=novel.url, published_at=novel.published_at, word_count=novel.word_count, tags=tags, caption=novel.caption, cover_url=novel.cover_url)

    @staticmethod
    def format_message(novel: PixivNovelData, subscription_names: list[str]) -> str:
        source = ", ".join(dict.fromkeys(subscription_names))
        parts = [f"[Pixiv novel update | subscriptions: {source}]\n{novel.title}"]
        if novel.author:
            parts.append(f"Author: {novel.author}")
        parts.append(f"Words: {novel.word_count:,}")
        if novel.tags:
            tags = list(dict.fromkeys(tag.strip() for tag in novel.tags if tag and tag.strip()))
            parts.append("Tags: " + " / ".join(tags))
        if novel.caption:
            parts.append("Summary: " + novel.caption[:500])
        parts.append(novel.url)
        return "\n".join(parts)

    @staticmethod
    def translation_source(novel: PixivNovelData) -> str:
        # Keep the author's account name exactly as published.
        parts = [f"Title: {novel.title}"]
        if novel.tags:
            tags = list(dict.fromkeys(tag.strip() for tag in novel.tags if tag and tag.strip()))
            parts.append("Tags: " + "; ".join(tags))
        if novel.caption:
            parts.append("Summary: " + novel.caption[:500])
        return "\n".join(part for part in parts if part)
