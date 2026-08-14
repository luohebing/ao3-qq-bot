import asyncio
from types import MethodType

from ao3_qq_bot.app import Application
from ao3_qq_bot.database import Database, utcnow
from ao3_qq_bot.models import GroupService, TranslationCache


def test_translation_cache_is_shared_and_invalidated_by_source_version(tmp_path) -> None:
    db = Database(f"sqlite:///{(tmp_path / 'translation-cache.db').as_posix()}")
    db.create_schema()
    with db.session() as session:
        session.add_all(
            [
                GroupService(
                    qq_group_id="g1",
                    enabled=False,
                    ao3_translation_enabled=True,
                    updated_at=utcnow(),
                ),
                GroupService(
                    qq_group_id="g2",
                    enabled=False,
                    ao3_translation_enabled=True,
                    updated_at=utcnow(),
                ),
            ]
        )

    app = Application.__new__(Application)
    app.db = db
    app._translation_cache_lock = asyncio.Lock()
    calls: list[list[str]] = []

    async def fake_run(self, group_id, platform, texts, *, many):  # type: ignore[no-untyped-def]
        calls.append(list(texts))
        return [f"译文：{text}" for text in texts]

    app._run_translation_in_thread = MethodType(fake_run, app)  # type: ignore[method-assign]

    async def scenario() -> None:
        first = await app._translate_many_for_group("g1", "ao3", ["Title: Work\nTags: mzen"], ["123"])
        second = await app._translate_many_for_group("g2", "ao3", ["Title: Work\nTags: mzen"], ["123"])
        changed = await app._translate_many_for_group("g2", "ao3", ["Title: Work\nTags: enmz"], ["123"])
        assert first == second == ["译文：Title: Work\nTags: mzen"]
        assert changed == ["译文：Title: Work\nTags: enmz"]

    asyncio.run(scenario())
    assert calls == [["Title: Work\nTags: mzen"], ["Title: Work\nTags: enmz"]]
    with db.session() as session:
        rows = list(session.query(TranslationCache).all())
        assert len(rows) == 1
        assert rows[0].source_text.endswith("Tags: enmz")
