from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Awaitable, Callable

import httpx
from sqlalchemy import select

from .ao3 import AO3Collector, AO3Error, WorkData
from .database import Database, utcnow
from .mihomo import MihomoClient
from .models import GroupService, Notification, Subscription, Work
from .render import CardRenderer

Send = Callable[[str, list[tuple[str, object | None]]], Awaitable[None]]
Translate = Callable[[str, str], Awaitable[str]]
TranslateMany = Callable[[str, list[str], list[str] | None], Awaitable[list[str]]]
logger = logging.getLogger(__name__)
NO_NEW_WORK_REPORT_INTERVAL_SECONDS = 720 * 60
# Keep notification text and the translation input in sync.  The previous
# 500-character cap silently chopped ordinary AO3 summaries before they ever
# reached the translator.
SUMMARY_MAX_CHARS = 1800


class SubscriptionService:
    def __init__(self, db: Database, collector: AO3Collector, mihomo: MihomoClient, send: Send, renderer: CardRenderer, translate: Translate, translate_many: TranslateMany) -> None:
        self.db, self.collector, self.mihomo, self.send = db, collector, mihomo, send
        self._failures: dict[int, int] = {}
        self._retry_after: dict[int, datetime] = {}
        self._subscription_locks: dict[int, asyncio.Lock] = {}
        # A group may have several subscriptions for overlapping AO3 tags.
        # Serialize checks within that group so the cross-subscription
        # notification lookup below is also safe when two manual checks arrive
        # at the same time.
        self._group_locks: dict[str, asyncio.Lock] = {}
        self._route_failures = 0
        self._route_recovery_lock = asyncio.Lock()
        self.renderer = renderer
        self.translate = translate
        self.translate_many = translate_many

    async def run_due(self) -> None:
        with self.db.session() as session:
            subscriptions = list(
                session.scalars(
                    select(Subscription).where(
                        Subscription.enabled.is_(True),
                        Subscription.qq_group_id.in_(
                            select(GroupService.qq_group_id).where(GroupService.enabled.is_(True))
                        ),
                    )
                )
            )
        for subscription in subscriptions:
            now = utcnow()
            retry_after = self._retry_after.get(subscription.id)
            if retry_after and now < retry_after:
                continue
            if not subscription.initialized:
                await self.check(subscription.id, "both")
                continue
            new_due = self._is_due(subscription.last_new_check_at, subscription.new_check_interval, now)
            updated_due = self._is_due(subscription.last_updated_check_at, subscription.updated_check_interval, now)
            if new_due and updated_due:
                await self.check(subscription.id, "both")
            elif new_due:
                await self.check(subscription.id, "new")
            elif updated_due:
                await self.check(subscription.id, "updated")

    @staticmethod
    def _is_due(last_check: datetime | None, interval_seconds: int, now: datetime) -> bool:
        if last_check is None:
            return True
        # SQLite does not preserve timezone information even for
        # DateTime(timezone=True); stored values are UTC by convention.
        if last_check.tzinfo is None:
            last_check = last_check.replace(tzinfo=UTC)
        return now - last_check >= timedelta(seconds=interval_seconds)

    async def check(self, subscription_id: int, kind: str = "both") -> str | None:
        with self.db.session() as session:
            subscription = session.get(Subscription, subscription_id)
            group_id = subscription.qq_group_id if subscription else f"missing:{subscription_id}"
        group_lock = self._group_locks.setdefault(group_id, asyncio.Lock())
        async with group_lock:
            lock = self._subscription_locks.setdefault(subscription_id, asyncio.Lock())
            async with lock:
                return await self._check_locked(subscription_id, kind)

    async def recover_route_for_error(self, error_message: str) -> bool:
        """Manually requested checks can recover before retrying the same row."""
        try:
            async with self._route_recovery_lock:
                selected = await self.mihomo.recover_ao3_route(self._failed_ao3_url(error_message))
                if selected:
                    await self.collector.reset_connection_pool()
            return selected is not None
        except httpx.HTTPError:
            logger.warning("Mihomo API unavailable during manual AO3 recovery", exc_info=True)
            return False

    async def recent_works(
        self, group_id: str, name: str, limit: int, order: str
    ) -> list[WorkData]:
        """Read current works from AO3; deliberately do not touch local history."""
        if order not in {"new", "updated"}:
            raise ValueError("排序类型只能是 new 或 updated")
        with self.db.session() as session:
            subscription = session.scalar(
                select(Subscription).where(
                    Subscription.qq_group_id == group_id, Subscription.name == name
                )
            )
            if not subscription:
                raise ValueError("未找到该订阅")
            tag_url = subscription.ao3_tag_url
        sort_column = "created_at" if order == "new" else "revised_at"
        works = await self.collector.tag_works(tag_url, sort_column=sort_column)
        selected = works[:limit]
        detailed: list[WorkData] = []
        for work in selected:
            try:
                detailed.append(await self.collector.details(work))
            except AO3Error as exc:
                logger.warning("AO3 work detail unavailable during recent query: %s", exc)
                detailed.append(work)
        return detailed

    async def _check_locked(self, subscription_id: int, kind: str) -> str | None:
        try:
            outgoing: list[tuple[str, str, str, str, str]] = []
            # Do not hold a SQLite session while awaiting network I/O or while
            # _process opens its own short write transaction.
            with self.db.session() as session:
                subscription = session.get(Subscription, subscription_id)
                if not subscription or not subscription.enabled:
                    return "订阅不存在或已停用。"
                initializing = not subscription.initialized
                mode, saved_feed_url, tag_url = (
                    subscription.mode,
                    subscription.ao3_feed_url,
                    subscription.ao3_tag_url,
                )
                report_group_id = subscription.qq_group_id
                report_name = subscription.name
                report_message_mode = subscription.message_mode
                report_interval = subscription.new_check_interval
            new_work_count: int | None = None
            fallback_tag_works: list[WorkData] | None = None
            if kind in {"new", "both"} and mode in {"new", "both"}:
                feed_url = await self.collector.optional_feed_url(saved_feed_url)
                if feed_url:
                    feed = await self.collector.feed(feed_url)
                else:
                    # Some low-volume AO3 tags have no Atom feed. The first
                    # sorted tag page is then the bounded new-work detector.
                    fallback_tag_works = await self.collector.tag_works(tag_url)
                    feed = fallback_tag_works
                # A silent first run only establishes a baseline. Avoid
                # fetching a detail page for every historical Feed entry.
                if not initializing:
                    with self.db.session() as session:
                        known_work_ids = set(
                            session.scalars(
                                select(Work.ao3_work_id).where(Work.subscription_id == subscription_id)
                            )
                        )
                    # Feed is only a new-work detector after initialization.
                    # Existing works are updated by the tag-list check below.
                    feed = [
                        await self._details_or_basic(work, "new-work detection")
                        for work in feed
                        if work.work_id not in known_work_ids
                    ]
                if not initializing:
                    new_work_count = len(feed)
                outgoing.extend(await self._process(
                    subscription_id,
                    feed,
                    "new",
                    suppress_notifications=initializing,
                    update_existing=False,
                ))
                self._record_new_check(subscription_id, feed_url or saved_feed_url)
            if kind in {"updated", "both"} and mode in {"updated", "both"}:
                works = fallback_tag_works if fallback_tag_works is not None else await self.collector.tag_works(tag_url)
                if not initializing:
                    with self.db.session() as session:
                        known_works = {
                            work.ao3_work_id: work
                            for work in session.scalars(
                                select(Work).where(Work.subscription_id == subscription_id)
                            )
                    }
                    for work in works:
                        previous = known_works.get(work.work_id)
                        if (
                            previous is None
                            or self._change_event(previous, work)
                            or self._needs_details(previous)
                        ):
                            await self._details_or_basic(work, "update detection")
                outgoing.extend(await self._process(subscription_id, works, "updated", suppress_notifications=initializing))
                self._record_updated_check(subscription_id)
            grouped: dict[str, list[tuple[str, str, str, str]]] = {}
            for group_id, message, message_mode, translation_source, work_id in outgoing:
                grouped.setdefault(group_id, []).append((message, message_mode, translation_source or "", work_id))
            for group_id, entries in grouped.items():
                translation_entries = [(source, work_id) for _, _, source, work_id in entries if source]
                sources = [source for source, _ in translation_entries]
                work_ids = [work_id for _, work_id in translation_entries]
                try:
                    translations = await self.translate_many(group_id, sources, work_ids) if sources else []
                except Exception:
                    logger.exception("AO3 batch translation failed; sending original text")
                    translations = [""] * len(sources)
                translated_iter = iter(translations)
                messages: list[tuple[str, str]] = []
                for message, message_mode, source, _ in entries:
                    translated = next(translated_iter) if source else ""
                    if translated:
                        message = f"{message}\n{translated}"
                    messages.append((message, message_mode))
                items = [
                    ("", self.renderer.render(message)) if mode == "image" else (message, None)
                    for message, mode in messages
                ]
                await self.send(group_id, items)
            if (
                new_work_count == 0
                and not initializing
                and report_interval >= NO_NEW_WORK_REPORT_INTERVAL_SECONDS
            ):
                report = (
                    f"【AO3 监听报告｜订阅：{report_name}】"
                    "本次检查未发现新作品，喵。"
                )
                report_item = (
                    ("", self.renderer.render(report))
                    if report_message_mode == "image"
                    else (report, None)
                )
                await self.send(report_group_id, [report_item])
            self.renderer.cleanup()
            self._failures.pop(subscription_id, None)
            self._retry_after.pop(subscription_id, None)
            self._route_failures = 0
            return None
        except AO3Error as exc:
            failures = self._failures.get(subscription_id, 0) + 1
            self._failures[subscription_id] = failures
            # Prevent a broken route from being retried every 30-second poll
            # tick. Manual /ao3 check remains available immediately.
            delay = min(900, 60 * (2 ** min(failures - 1, 4)))
            self._retry_after[subscription_id] = utcnow() + timedelta(seconds=delay)
            self.db.record_error("ao3", str(exc))
            logger.warning("AO3 check failed (%s consecutive): %s", failures, exc)
            self._route_failures += 1
            if self._route_failures >= 2:
                async with self._route_recovery_lock:
                    if self._route_failures >= 2:
                        # Reset before awaiting so a manual all-subscriptions
                        # check cannot launch one expensive node scan per row.
                        self._route_failures = 0
                        try:
                            selected = await self.mihomo.recover_ao3_route(
                                self._failed_ao3_url(str(exc))
                            )
                            if selected:
                                await self.collector.reset_connection_pool()
                                logger.warning("Mihomo switched the AO3 route to a healthy candidate")
                        except httpx.HTTPError:  # type: ignore[name-defined]
                            logger.warning("Mihomo API unavailable", exc_info=True)
            return f"AO3 访问失败：{exc}"
        except Exception as exc:
            self.db.record_error("subscription", repr(exc))
            logger.exception("Subscription check crashed")
            return "检查时发生内部错误；详情已记录到本机日志。"

    @staticmethod
    def _failed_ao3_url(message: str) -> str | None:
        match = re.search(r"https://archiveofourown\.org/\S+", message)
        return match.group(0).rstrip(".") if match else None

    def _record_new_check(self, subscription_id: int, feed_url: str) -> None:
        with self.db.session() as session:
            subscription = session.get(Subscription, subscription_id)
            if subscription:
                subscription.ao3_feed_url = feed_url
                subscription.last_new_check_at = utcnow()

    def _record_updated_check(self, subscription_id: int) -> None:
        with self.db.session() as session:
            subscription = session.get(Subscription, subscription_id)
            if subscription:
                subscription.last_updated_check_at = utcnow()

    async def _details_or_basic(self, work: WorkData, context: str) -> WorkData:
        """A slow optional work page must not fail an otherwise valid update."""
        try:
            return await self.collector.details(work)
        except AO3Error as exc:
            logger.warning("AO3 work detail unavailable during %s; using basic data: %s", context, exc)
            self.db.record_error("ao3-detail", f"{context}: {exc}")
            return work

    async def _process(
        self,
        subscription_id: int,
        incoming: list[WorkData],
        source: str,
        *,
        suppress_notifications: bool = False,
        update_existing: bool = True,
    ) -> list[tuple[str, str, str, str]]:
        # Keep DB transactions short: all networking happened before this point.
        outgoing: list[tuple[str, str, str, str, str]] = []
        with self.db.session() as session:
            subscription = session.get(Subscription, subscription_id)
            if not subscription:
                return []
            initial = suppress_notifications or not subscription.initialized
            for item in incoming:
                existing = session.scalar(select(Work).where(Work.subscription_id == subscription_id, Work.ao3_work_id == item.work_id))
                if existing is None:
                    event = "new"
                    existing = self._new_work(subscription_id, item)
                    session.add(existing)
                else:
                    event = self._change_event(existing, item)
                    if update_existing:
                        self._update_work(existing, item)
                    else:
                        event = None
                if event and not initial:
                    key = self._event_key(item, event)
                    # Notification history used to be unique only per
                    # subscription.  That allowed one work matching two tags
                    # in the same group to be sent twice.  Treat the group as
                    # the delivery scope while retaining per-subscription
                    # history for existing data and diagnostics.
                    already_sent = session.scalar(
                        select(Notification.id)
                        .join(Subscription, Subscription.id == Notification.subscription_id)
                        .where(
                            Subscription.qq_group_id == subscription.qq_group_id,
                            Notification.ao3_work_id == item.work_id,
                            Notification.event_key == key,
                        )
                    )
                    if not already_sent:
                        session.add(Notification(subscription_id=subscription_id, ao3_work_id=item.work_id, event_key=key, event_type=event, sent_at=utcnow()))
                        outgoing.append(
                            (
                                subscription.qq_group_id,
                                self.format_message(item, event, subscription_name=subscription.name),
                                subscription.message_mode,
                                self.translation_source(item),
                                item.work_id,
                            )
                        )
                    else:
                        logger.info(
                            "AO3 notification suppressed for overlapping subscription group=%s work=%s event=%s",
                            subscription.qq_group_id,
                            item.work_id,
                            key,
                        )
            subscription.initialized = True
        return outgoing

    @staticmethod
    def translation_source(item: WorkData) -> str:
        """Keep the original notification intact and translate its rich text below it."""
        # Author handles are identifiers, not prose: retain their original
        # display in the main card and never feed them to a translator.
        parts = [f"Title: {item.title}"]
        parts.extend(f"Fandom: {value}" for value in item.fandoms)
        if item.relationships:
            parts.append("Relationships: " + "; ".join(item.relationships))
        if item.characters:
            parts.append("Characters: " + "; ".join(item.characters))
        if item.tags:
            # AO3 works can have many freeform tags.  The collector already
            # retrieves the complete list; do not silently hide everything
            # after the first eight in the translation source.
            parts.append("Tags: " + "; ".join(item.tags))
        if item.summary:
            parts.append("Summary: " + item.summary[:SUMMARY_MAX_CHARS])
        return "\n".join(part for part in parts if part)

    @staticmethod
    def _new_work(subscription_id: int, item: WorkData) -> Work:
        now = utcnow()
        return Work(subscription_id=subscription_id, ao3_work_id=item.work_id, title=item.title, authors=item.authors, url=item.url, published_at=item.published_at, updated_at_ao3=item.updated_at, chapters_current=item.chapters_current, chapters_total=item.chapters_total, word_count=item.word_count, completion_status=item.complete, metadata_json=json.dumps(asdict(item), default=str, ensure_ascii=False), first_seen_at=now, last_seen_at=now)

    @staticmethod
    def _update_work(work: Work, item: WorkData) -> None:
        work.title, work.authors, work.url = item.title, item.authors, item.url
        work.updated_at_ao3, work.chapters_current, work.chapters_total = item.updated_at, item.chapters_current, item.chapters_total
        work.word_count, work.completion_status, work.last_seen_at = item.word_count, item.complete, utcnow()
        work.metadata_json = json.dumps(asdict(item), default=str, ensure_ascii=False)

    @staticmethod
    def _change_event(work: Work, item: WorkData) -> str | None:
        if item.chapters_current > work.chapters_current:
            return "chapter"
        if item.complete and not work.completion_status:
            return "complete"
        if item.chapters_total != work.chapters_total and item.chapters_total != "?":
            return "chapter_total"
        return None

    @staticmethod
    def _needs_details(work: Work) -> bool:
        """Return whether an earlier fallback record should be enriched.

        Tag-list pages provide title/chapter/word-count data but no rich AO3
        metadata.  If the detail request failed during an earlier check, the
        old row can otherwise remain permanently incomplete because no chapter
        change is required to enter the detail-fetch branch.
        """
        try:
            metadata = json.loads(work.metadata_json or "{}")
        except (TypeError, json.JSONDecodeError):
            return True
        detail_fields = (
            "rating", "warnings", "categories", "fandoms", "relationships",
            "characters", "tags", "language", "summary",
        )
        return not any(metadata.get(field) for field in detail_fields)

    @staticmethod
    def _event_key(item: WorkData, event: str) -> str:
        return f"{event}:{item.chapters_current}/{item.chapters_total}:{int(item.complete)}"

    @staticmethod
    def format_message(item: WorkData, event: str, subscription_name: str | None = None) -> str:
        labels = {"new": "AO3 新作品", "chapter": "AO3 新章节", "complete": "AO3 已完结", "chapter_total": "AO3 章节数变化"}
        label = labels.get(event, "AO3 更新")
        if subscription_name:
            label += f"｜订阅：{subscription_name}"
        parts = [f"【{label}】{item.title}"]
        if item.authors:
            parts.append(f"作者：{item.authors}")
        if item.rating:
            parts.append(f"分级：{SubscriptionService._translate_rating(item.rating)}")
        if item.warnings:
            parts.append(f"警告：{SubscriptionService._translate_warning(item.warnings)}")
        if item.categories:
            parts.append("分类：" + "；".join(SubscriptionService._translate_category(value) for value in item.categories))
        if item.fandoms:
            parts.append("原作：" + "；".join(item.fandoms))
        if item.relationships:
            parts.append("关系：" + "；".join(item.relationships))
        if item.characters:
            parts.append("人物：" + "；".join(item.characters))
        if item.tags:
            # Keep the complete AO3 freeform-tag list in the notification.
            parts.append("标签：" + "；".join(item.tags))
        if item.language:
            parts.append(f"语言：{item.language}")
        parts.append(f"章节：{item.chapters_current}/{item.chapters_total}｜字数：{item.word_count:,}")
        if item.summary:
            parts.append("简介：" + item.summary[:SUMMARY_MAX_CHARS])
        parts.append(item.url)
        return "\n".join(parts)

    @staticmethod
    def _translate_rating(value: str) -> str:
        return {
            "General Audiences": "全年龄（General Audiences）",
            "Teen And Up Audiences": "青少年及以上（Teen And Up Audiences）",
            "Mature": "成熟向（Mature）",
            "Explicit": "限制级（Explicit）",
            "Not Rated": "未分级（Not Rated）",
        }.get(value, value)

    @staticmethod
    def _translate_category(value: str) -> str:
        return {
            "F/F": "女/女（F/F）",
            "F/M": "女/男（F/M）",
            "Gen": "无配对（Gen）",
            "M/M": "男/男（M/M）",
            "Multi": "多重关系（Multi）",
            "Other": "其他（Other）",
        }.get(value, value)

    @staticmethod
    def _translate_warning(value: str) -> str:
        return {
            "No Archive Warnings Apply": "无适用警告（No Archive Warnings Apply）",
            "Creator Chose Not To Use Archive Warnings": "作者选择不使用警告（Creator Chose Not To Use Archive Warnings）",
            "Graphic Depictions Of Violence": "暴力描写（Graphic Depictions Of Violence）",
            "Major Character Death": "主要角色死亡（Major Character Death）",
            "Rape/Non-Con": "强奸/非自愿（Rape/Non-Con）",
            "Underage": "未成年（Underage）",
        }.get(value, value)
