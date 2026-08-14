from __future__ import annotations

import threading
import time
import tomllib
from pathlib import Path

from ao3_qq_bot.translation import LocalTranslator
import ao3_qq_bot.translation as translation_module
from ao3_qq_bot.pixiv import PixivCollector
from ao3_qq_bot.settings import Settings
from ao3_qq_bot.translation import (
    _clean_translation_text,
    _clean_tag_translation,
    _is_bad_translation_output,
    _is_repetitive_summary,
    _summary_chunks,
    _translation_max_new_tokens,
)
from ao3_qq_bot.translation import _SUMMARY_CHUNK_CHARS


def test_tag_translation_rejects_cross_tag_hallucinations_and_numbers() -> None:
    assert _clean_tag_translation("2026瑞绘周", "2026瑞绘周") == "2026瑞绘周"
    assert _clean_tag_translation("Akiyama Mizuki", "晓山瑞希; 东云绘名") == ""
    assert _clean_tag_translation("R-18", "R-19") == ""
    assert _clean_tag_translation("Unknown Tag", "N3") == ""


def test_name_placeholders_do_not_collide_at_two_digits() -> None:
    translator = object.__new__(LocalTranslator)
    translator.glossary = {chr(65 + index): f"角色{index}" for index in range(12)}
    result = translator._translate_one(
        "Characters: " + "; ".join(chr(65 + index) for index in range(12))
    )
    assert result == "人物：" + "; ".join(f"角色{index}" for index in range(12))


def test_translation_input_strips_pixiv_markup_and_links() -> None:
    value = '<p>Hello<br/>world</p><a href="https://example.com/?q=x">read more</a>'
    assert _clean_translation_text(value) == "Hello world read more"


def test_repetitive_summary_is_rejected_before_model_call() -> None:
    assert _is_repetitive_summary("N" * 1200)
    normal = " ".join(f"word{index:04d}" for index in range(600))
    assert not _is_repetitive_summary(normal)


def test_repetitive_model_output_is_rejected() -> None:
    assert _is_bad_translation_output("正常开头。" + "格" * 200)
    assert not _is_bad_translation_output("这是一个简短、正常的中文简介。")


def test_long_normal_summary_is_split_into_bounded_chunks() -> None:
    chunks = _summary_chunks("A sentence about a story. " * 100)
    assert len(chunks) > 1
    assert all(len(chunk) <= _SUMMARY_CHUNK_CHARS for chunk in chunks)


def test_summary_chunks_keep_all_normal_text() -> None:
    value = (
        "Mizuki and Ena meet in a small town. "
        "A chance encounter brings them together. "
        "They learn to trust each other."
    )
    assert " ".join(_summary_chunks(value)) == value


def test_translation_generation_budget_scales_with_field_length() -> None:
    assert _translation_max_new_tokens("short title") == 107
    assert _translation_max_new_tokens("x" * 128) == 224
    assert _translation_max_new_tokens("x" * 1000) == 384


def test_pixiv_api_caption_is_plain_text() -> None:
    novel = PixivCollector._from_api(
        {
            "id": 123,
            "title": "Novel",
            "text_length": 2223,
            "caption": '<p>第一行<br>第二行</p><a href="https://example.com">link</a>',
            "user": {"name": "author"},
        }
    )
    assert novel.caption == "第一行 第二行 link"
    assert novel.word_count == 2223


def test_translation_backend_paths_are_selectable() -> None:
    nllb = Settings(AO3_TRANSLATION_BACKEND="nllb")
    gemma = Settings(AO3_TRANSLATION_BACKEND="translategemma")
    assert nllb.resolved_translation_model_dir.name == "nllb-200-distilled-600M"
    assert gemma.resolved_translation_model_dir.name == "translategemma-4b-it"


def test_local_translation_dependencies_are_optional() -> None:
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    base = "\n".join(project["project"]["dependencies"])
    assert "transformers" not in base
    assert "accelerate" not in base
    assert any(item.startswith("torch") for item in project["project"]["optional-dependencies"]["translation-local"])


def test_remote_chain_falls_from_deepl_quota_to_azure(monkeypatch) -> None:
    class FakeResponse:
        def __init__(self, status_code: int, payload: object) -> None:
            self.status_code = status_code
            self._payload = payload
            self.text = str(payload)

        def json(self):  # type: ignore[no-untyped-def]
            return self._payload

    class FakeClient:
        def post(self, url, **kwargs):  # type: ignore[no-untyped-def]
            if "api-free.deepl.com" in url:
                return FakeResponse(456, {"message": "quota exceeded"})
            return FakeResponse(200, [{"translations": [{"text": "你好"}]}])

        def close(self) -> None:
            pass

    monkeypatch.setattr(translation_module.httpx, "Client", lambda **kwargs: FakeClient())
    translator = object.__new__(LocalTranslator)
    translator._remote_order = ("deepl", "azure")
    translator.deepl_api_key = "deepl-key"
    translator.azure_api_key = "azure-key"
    translator.azure_region = None
    translator.azure_endpoint = "https://api.cognitive.microsofttranslator.com"
    translator.proxy_url = None
    translator.remote_timeout = 1.0
    translator._remote_clients = {}
    translator._remote_client_lock = __import__("threading").Lock()
    translator._remote_disabled = {}
    translator._remote_cooldowns = {}

    assert translator._translate_remote("Hello", "en", {}) == "你好"
    assert "deepl" in translator._remote_disabled


def test_local_model_is_unloaded_after_idle_timeout() -> None:
    translator = object.__new__(LocalTranslator)
    translator.idle_unload_seconds = 0.02
    translator._model = object()
    translator._torch = None
    translator._lock = threading.Lock()
    translator._idle_timer = None
    translator._model_last_used = 0.0

    translator._touch_local_model()
    time.sleep(0.08)
    assert translator._model is None
