from __future__ import annotations

import asyncio
import hashlib
import logging
import threading
import time
from contextlib import suppress
from pathlib import Path

from .ao3 import AO3Collector, atom_feed_url
from .database import Database, utcnow
from .erfen import ErfenService
from .mihomo import MihomoClient
from .models import GroupService, Subscription, TranslationCache
from .pixiv import PixivCollector
from .pixiv_service import PixivSubscriptionService
from .render import CardRenderer
from .service import SubscriptionService
from .settings import Settings
from .translation import LocalTranslator


logger = logging.getLogger(__name__)
# Bump this whenever translation assembly/chunking changes.  Cached text from
# the old 500-character/long-chunk path was known to contain truncated
# summaries and must not be reused after the fix.
TRANSLATION_CACHE_VERSION = "summary-v2-20260810"


class Application:
    def __init__(self, settings: Settings, send, send_pixiv=None, send_erfen=None, send_erfen_cat=None) -> None:  # type: ignore[no-untyped-def]
        self.settings = settings
        settings.resolved_data_dir.mkdir(parents=True, exist_ok=True)
        settings.resolved_log_dir.mkdir(parents=True, exist_ok=True)
        self.db = Database(settings.resolved_database_url)
        self.renderer = CardRenderer(settings.resolved_data_dir / "message_cards")
        self.collector = AO3Collector(settings.proxy_url)
        # Loading NLLB is deliberately deferred until a group enables
        # translation and a notification actually needs it.
        self.translator = LocalTranslator(
            settings.resolved_translation_model_dir,
            Path(__file__).parent / "data" / "prsk_name_map.json",
            backend=settings.translation_backend,
            local_backend=settings.translation_local_backend,
            quantization=settings.translation_quantization,
            torchao_group_size=settings.translation_torchao_group_size,
            proxy_url=settings.proxy_url,
            deepl_api_key=settings.translation_deepl_api_key,
            azure_api_key=settings.translation_azure_key,
            azure_region=settings.translation_azure_region,
            azure_endpoint=settings.translation_azure_endpoint,
            remote_timeout=settings.translation_api_timeout_seconds,
            idle_unload_seconds=settings.translation_idle_unload_seconds,
        )
        # Prevent two groups polling the same work at once from both missing
        # the persistent cache and spending an API/model request.
        self._translation_cache_lock = asyncio.Lock()
        self.service = SubscriptionService(
            self.db,
            self.collector,
            MihomoClient(
                settings.mihomo_api_url,
                settings.mihomo_api_secret,
                settings.mihomo_selector_group,
                settings.mihomo_auto_group,
            ),
            send,
            self.renderer,
            self.translate_ao3_for_group,
            self.translate_ao3_many_for_group,
        )
        self.pixiv_collector = PixivCollector(
            settings.proxy_url,
            settings.resolved_data_dir / "pixiv_covers",
            settings.resolved_pixiv_auth_file,
            settings.pixiv_refresh_token,
        )
        self.pixiv_service = PixivSubscriptionService(self.db, self.pixiv_collector, send_pixiv or (lambda group, items: send(group, items)), settings.pixiv_check_interval_seconds, settings.pixiv_cover_cache_days, self.renderer, self.pixiv_show_cover, self.translate_pixiv_for_group, self.translate_pixiv_many_for_group)
        self.erfen_service = ErfenService(
            self.db,
            send_erfen or (lambda group, _: None),
            send_erfen_cat or (lambda group, _: None),
            settings.resolved_data_dir / "erfen_cats",
            settings.resolved_data_dir / "erfen_media",
        )
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.db.create_schema()
        await self.pixiv_collector.start()
        self.task = asyncio.create_task(self._poll_loop(), name="ao3-subscription-poller")

    async def stop(self) -> None:
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        await self.collector.close()
        await self.pixiv_collector.close()
        self.translator.close()

    async def _poll_loop(self) -> None:
        while True:
            cycle_started = time.perf_counter()
            try:
                for service_name, run_due in (
                    ("ao3", self.service.run_due),
                    ("pixiv", self.pixiv_service.run_due),
                    ("erfen", self.erfen_service.run_due),
                ):
                    service_started = time.perf_counter()
                    await run_due()
                    service_elapsed = time.perf_counter() - service_started
                    if service_elapsed >= 0.5:
                        logger.info(
                            "Poll service completed name=%s elapsed=%.2fs",
                            service_name,
                            service_elapsed,
                        )
            except Exception:
                # A transient SQLite/controller failure must not silently kill
                # the long-lived scheduling task.
                logger.exception("AO3 poll loop iteration crashed; will retry")
            cycle_elapsed = time.perf_counter() - cycle_started
            if cycle_elapsed >= 0.5:
                logger.info("Poll cycle completed elapsed=%.2fs", cycle_elapsed)
            await asyncio.sleep(self.settings.poll_tick_seconds)

    def add_subscription(self, group_id: str, name: str, tag_url: str, mode: str, initialization: str, user_id: str) -> None:
        if mode not in {"new", "updated", "both"} or initialization not in {"silent", "latest_n", "recent_days"}:
            raise ValueError("invalid mode or initialization mode")
        now = utcnow()
        with self.db.session() as session:
            if session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first():
                raise ValueError("该群已存在同名订阅")
            session.add(Subscription(name=name, qq_group_id=group_id, ao3_tag_url=tag_url, ao3_feed_url=atom_feed_url(tag_url), mode=mode, initialization_mode=initialization, created_by=user_id, created_at=now, updated_at=now))

    def list_subscriptions(self, group_id: str) -> list[Subscription]:
        with self.db.session() as session:
            return list(session.query(Subscription).filter_by(qq_group_id=group_id).order_by(Subscription.name))

    def set_enabled(self, group_id: str, name: str, enabled: bool) -> bool:
        with self.db.session() as session:
            item = session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first()
            if not item:
                return False
            item.enabled, item.updated_at = enabled, utcnow()
            return True

    def set_ao3_interval(self, group_id: str, name: str, minutes: int) -> bool:
        with self.db.session() as session:
            item = session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first()
            if not item:
                return False
            item.new_check_interval = item.updated_check_interval = minutes * 60
            item.updated_at = utcnow()
            return True

    def set_ao3_message_mode(self, group_id: str, name: str, mode: str) -> bool:
        with self.db.session() as session:
            item = session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first()
            if not item:
                return False
            item.message_mode, item.updated_at = mode, utcnow()
            return True

    def ao3_group_image_mode(self, group_id: str) -> bool:
        with self.db.session() as session:
            return session.query(Subscription).filter_by(qq_group_id=group_id, message_mode="image").first() is not None

    def ao3_message_mode(self, group_id: str, name: str) -> str:
        with self.db.session() as session:
            row = session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first()
            return row.message_mode if row else "text"

    def rename_subscription(self, group_id: str, old_name: str, new_name: str) -> bool:
        if not new_name.strip():
            raise ValueError("新订阅名称不能为空")
        with self.db.session() as session:
            item = session.query(Subscription).filter_by(qq_group_id=group_id, name=old_name).first()
            if not item:
                return False
            duplicate = session.query(Subscription).filter_by(qq_group_id=group_id, name=new_name).first()
            if duplicate and duplicate.id != item.id:
                raise ValueError("本群已存在同名订阅")
            item.name, item.updated_at = new_name, utcnow()
            return True

    def remove_subscription(self, group_id: str, name: str) -> bool:
        with self.db.session() as session:
            item = session.query(Subscription).filter_by(qq_group_id=group_id, name=name).first()
            if not item:
                return False
            session.delete(item)
            return True

    def set_group_service_enabled(self, group_id: str, enabled: bool) -> None:
        with self.db.session() as session:
            item = session.get(GroupService, group_id)
            if item is None:
                session.add(GroupService(qq_group_id=group_id, enabled=enabled, updated_at=utcnow()))
            else:
                item.enabled, item.updated_at = enabled, utcnow()

    def translation_enabled(self, group_id: str, platform: str) -> bool:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            return bool(group and getattr(group, f"{platform}_translation_enabled"))

    def set_translation_enabled(self, group_id: str, platform: str, enabled: bool) -> None:
        if platform not in {"ao3", "pixiv"}:
            raise ValueError("unknown translation platform")
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            if group is None:
                session.add(GroupService(qq_group_id=group_id, enabled=False, updated_at=utcnow(), **{f"{platform}_translation_enabled": enabled}))
            else:
                setattr(group, f"{platform}_translation_enabled", enabled)
                group.updated_at = utcnow()

    async def _translate_for_group(self, group_id: str, platform: str, text: str, work_id: str | None = None) -> str:
        if not self.translation_enabled(group_id, platform):
            return ""
        result = await self._translate_many_for_group(group_id, platform, [text], [work_id] if work_id else None)
        return result[0] if result else ""

    async def translate_ao3_for_group(self, group_id: str, text: str, work_id: str | None = None) -> str:
        return await self._translate_for_group(group_id, "ao3", text, work_id)

    async def _translate_many_for_group(
        self,
        group_id: str,
        platform: str,
        texts: list[str],
        work_ids: list[str | None] | None = None,
    ) -> list[str]:
        if not self.translation_enabled(group_id, platform):
            return [""] * len(texts)
        if not texts:
            return []
        if work_ids is not None and len(work_ids) != len(texts):
            raise ValueError("translation work_ids must match texts")
        normalized_ids = work_ids or [None] * len(texts)
        async with self._translation_cache_lock:
            results = [""] * len(texts)
            cache_keys: dict[int, tuple[str, str]] = {}
            for index, (text, work_id) in enumerate(zip(texts, normalized_ids, strict=True)):
                if work_id and text:
                    source_hash = hashlib.sha256(
                        f"{platform}\0{TRANSLATION_CACHE_VERSION}\0{work_id}\0{text}".encode("utf-8")
                    ).hexdigest()
                    cache_keys[index] = (str(work_id), source_hash)
            if cache_keys:
                with self.db.session() as session:
                    rows = list(
                        session.query(TranslationCache).filter(
                            TranslationCache.platform == platform,
                            TranslationCache.work_id.in_({key[0] for key in cache_keys.values()}),
                            TranslationCache.source_hash.in_({key[1] for key in cache_keys.values()}),
                        )
                    )
                by_key = {(row.work_id, row.source_hash): row.translated_text for row in rows}
                for index, key in cache_keys.items():
                    if by_key.get(key):
                        results[index] = by_key[key]
            missing = [index for index, value in enumerate(results) if not value]
            logger.info(
                "Translation cache platform=%s group=%s hits=%d misses=%d total=%d",
                platform,
                group_id,
                len(texts) - len(missing),
                len(missing),
                len(texts),
            )
            if missing:
                source_texts = [texts[index] for index in missing]
                translated = await self._run_translation_in_thread(group_id, platform, source_texts, many=True)
                assert isinstance(translated, list)
                for index, value in zip(missing, translated, strict=False):
                    results[index] = value or ""
                if cache_keys:
                    now = utcnow()
                    with self.db.session() as session:
                        for index, value in zip(missing, translated, strict=False):
                            if not value or index not in cache_keys:
                                continue
                            work_id, source_hash = cache_keys[index]
                            # A changed tag/summary creates a new source hash;
                            # discard the obsolete version for this work.
                            session.query(TranslationCache).filter(
                                TranslationCache.platform == platform,
                                TranslationCache.work_id == work_id,
                                TranslationCache.source_hash != source_hash,
                            ).delete(synchronize_session=False)
                            row = session.query(TranslationCache).filter_by(
                                platform=platform, work_id=work_id, source_hash=source_hash
                            ).first()
                            if row is None:
                                session.add(TranslationCache(
                                    platform=platform,
                                    work_id=work_id,
                                    source_hash=source_hash,
                                    source_text=texts[index],
                                    translated_text=value,
                                    created_at=now,
                                    updated_at=now,
                                ))
                            else:
                                row.source_text = texts[index]
                                row.translated_text = value
                                row.updated_at = now
            return results

    async def _run_translation_in_thread(
        self,
        group_id: str,
        platform: str,
        texts: list[str],
        *,
        many: bool,
    ) -> str | list[str]:
        """Run translation with timings for event-loop/thread-pool diagnostics.

        ``asyncio.to_thread`` can itself wait for a worker.  Measuring inside
        the worker separately from the await duration lets us distinguish that
        queueing from model/lock/generation time in the translator logs.
        """
        request_started = time.perf_counter()
        trace_id = f"{platform}:{group_id}:{time.time_ns()}"

        def worker() -> str | list[str]:
            worker_started = time.perf_counter()
            logger.info(
                "Translation worker started trace=%s platform=%s group=%s mode=%s count=%d thread=%s queue_wait=%.2fs",
                trace_id,
                platform,
                group_id,
                "many" if many else "single",
                len(texts),
                threading.get_ident(),
                worker_started - request_started,
            )
            if many:
                result = self.translator.translate_many(texts, trace_id=trace_id)
            else:
                result = self.translator.translate(texts[0], trace_id=trace_id)
            worker_elapsed = time.perf_counter() - worker_started
            logger.info(
                "Translation worker completed trace=%s platform=%s group=%s mode=%s count=%d worker=%.2fs request=%.2fs",
                trace_id,
                platform,
                group_id,
                "many" if many else "single",
                len(texts),
                worker_elapsed,
                time.perf_counter() - request_started,
            )
            return result

        return await asyncio.to_thread(worker)

    async def translate_ao3_many_for_group(
        self, group_id: str, texts: list[str], work_ids: list[str | None] | None = None
    ) -> list[str]:
        return await self._translate_many_for_group(group_id, "ao3", texts, work_ids)

    async def translate_pixiv_for_group(self, group_id: str, text: str, work_id: str | None = None) -> str:
        return await self._translate_for_group(group_id, "pixiv", text, work_id)

    async def translate_pixiv_many_for_group(
        self, group_id: str, texts: list[str], work_ids: list[str | None] | None = None
    ) -> list[str]:
        return await self._translate_many_for_group(group_id, "pixiv", texts, work_ids)

    async def recent_works(self, group_id: str, name: str, limit: int, order: str):  # type: ignore[no-untyped-def]
        return await self.service.recent_works(group_id, name, limit, order)

    async def recover_route_for_error(self, error_message: str) -> bool:
        return await self.service.recover_route_for_error(error_message)

    def add_pixiv_subscription(self, group_id: str, name: str, tag: str, user_id: str) -> None:
        from .models import PixivSubscription
        if not tag.strip():
            raise ValueError("Pixiv 标签不能为空")
        with self.db.session() as session:
            if session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first():
                raise ValueError("本群已存在同名 Pixiv 订阅")
            now = utcnow()
            session.add(PixivSubscription(name=name, qq_group_id=group_id, tag=tag.strip(), created_by=user_id, created_at=now, updated_at=now))

    def list_pixiv_subscriptions(self, group_id: str):  # type: ignore[no-untyped-def]
        from .models import PixivSubscription
        with self.db.session() as session:
            return list(session.query(PixivSubscription).filter_by(qq_group_id=group_id).order_by(PixivSubscription.name))

    def set_pixiv_enabled(self, group_id: str, name: str, enabled: bool) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first()
            if not row:
                return False
            row.enabled, row.updated_at = enabled, utcnow()
            return True

    def set_pixiv_interval(self, group_id: str, name: str, minutes: int) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first()
            if not row:
                return False
            row.check_interval, row.updated_at = minutes * 60, utcnow()
            return True

    def set_pixiv_message_mode(self, group_id: str, name: str, mode: str) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first()
            if not row:
                return False
            row.message_mode, row.updated_at = mode, utcnow()
            return True

    def pixiv_message_mode(self, group_id: str, name: str) -> str:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first()
            return row.message_mode if row else "text"

    def pixiv_group_image_mode(self, group_id: str) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            return session.query(PixivSubscription).filter_by(qq_group_id=group_id, message_mode="image").first() is not None

    def pixiv_show_cover(self, group_id: str) -> bool:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            return bool(group and group.pixiv_show_cover)

    def pixiv_auth_status(self) -> dict[str, object]:
        return self.pixiv_collector.auth_status()

    def set_pixiv_show_cover(self, group_id: str, enabled: bool) -> None:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            if group is None:
                session.add(GroupService(qq_group_id=group_id, enabled=False, pixiv_show_cover=enabled, updated_at=utcnow()))
            else:
                group.pixiv_show_cover, group.updated_at = enabled, utcnow()

    def rename_pixiv_subscription(self, group_id: str, old_name: str, new_name: str) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=old_name).first()
            if not row:
                return False
            if session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=new_name).first():
                raise ValueError("本群已存在同名 Pixiv 订阅")
            row.name, row.updated_at = new_name, utcnow()
            return True

    def remove_pixiv_subscription(self, group_id: str, name: str) -> bool:
        from .models import PixivSubscription
        with self.db.session() as session:
            row = session.query(PixivSubscription).filter_by(qq_group_id=group_id, name=name).first()
            if not row:
                return False
            session.delete(row)
            return True

    async def recent_pixiv_novels(self, group_id: str, name: str, limit: int):  # type: ignore[no-untyped-def]
        return await self.pixiv_service.recent_novels(group_id, name, limit)


def configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
