import asyncio
from datetime import UTC, datetime
from pathlib import Path

from ao3_qq_bot.ao3 import WorkData

from ao3_qq_bot.database import Database, utcnow
from ao3_qq_bot.models import Subscription
from ao3_qq_bot.service import SubscriptionService


def test_chapter_change_is_detected() -> None:
    old = SubscriptionService._new_work(1, WorkData(work_id="1", title="t", url="https://example.test/works/1", chapters_current=2, chapters_total="5"))
    assert SubscriptionService._change_event(old, WorkData(work_id="1", title="t", url="https://example.test/works/1", chapters_current=3, chapters_total="5")) == "chapter"


def test_formatter_includes_localized_metadata() -> None:
    message = SubscriptionService.format_message(
        WorkData(
            work_id="1",
            title="t",
            url="https://example.test/works/1",
            rating="General Audiences",
            warnings="No Archive Warnings Apply",
            categories=["F/F"],
            fandoms=["Example Fandom"],
            characters=["Example Character"],
            chapters_current=1,
            chapters_total="1",
            word_count=100,
            summary="Example summary",
        ),
        "new",
    )
    assert "全年龄" in message
    assert "女/女" in message
    assert "人物：Example Character" in message
    assert "简介：Example summary" in message


def test_formatter_does_not_use_the_old_500_character_summary_cap() -> None:
    summary = "A long summary. " * 70
    message = SubscriptionService.format_message(
        WorkData(work_id="1", title="t", url="https://example.test/works/1", summary=summary),
        "new",
    )
    assert summary[:1200] in message


def test_formatter_labels_subscription_source() -> None:
    message = SubscriptionService.format_message(
        WorkData(work_id="1", title="t", url="https://example.test/works/1"),
        "new",
        subscription_name="测试源",
    )
    assert message.startswith("【AO3 新作品｜订阅：测试源】")


def test_due_check_accepts_sqlite_naive_utc_timestamp() -> None:
    assert SubscriptionService._is_due(
        datetime(2026, 8, 1, 0, 0), 60, datetime(2026, 8, 1, 0, 2, tzinfo=UTC)
    )


def test_overlapping_subscriptions_in_one_group_send_one_notification(tmp_path: Path) -> None:
    db = Database(f"sqlite:///{(tmp_path / 'dedup.db').as_posix()}")
    db.create_schema()
    now = utcnow()
    with db.session() as session:
        session.add_all(
            [
                Subscription(
                    id=1, name="mzen", qq_group_id="g", ao3_tag_url="tag-a", ao3_feed_url="",
                    initialized=True, enabled=True, created_by="u", created_at=now, updated_at=now,
                ),
                Subscription(
                    id=2, name="enmz", qq_group_id="g", ao3_tag_url="tag-b", ao3_feed_url="",
                    initialized=True, enabled=True, created_by="u", created_at=now, updated_at=now,
                ),
            ]
        )
    service = SubscriptionService(
        db, object(), object(), lambda *_: None, object(), lambda *_: "", lambda *_: [],  # type: ignore[arg-type]
    )
    item = WorkData(work_id="90007516", title="headcanons", url="https://archiveofourown.org/works/90007516")
    first = asyncio.run(service._process(1, [item], "new"))
    second = asyncio.run(service._process(2, [item], "new"))
    assert len(first) == 1
    assert second == []
