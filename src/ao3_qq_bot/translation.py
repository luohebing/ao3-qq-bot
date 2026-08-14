from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import OrderedDict
from html import unescape
from pathlib import Path
from urllib.parse import urlencode

import httpx
from langdetect import DetectorFactory, detect

DetectorFactory.seed = 0
logger = logging.getLogger(__name__)

SHORT_GLOSSARY = {
    "Ichika": "一歌", "Saki": "咲希", "Honami": "穗波", "Shiho": "志步",
    "Minori": "实乃理", "Haruka": "遥", "Airi": "爱莉", "Shizuku": "雫",
    "Kohane": "心羽", "Akito": "彰人", "Toya": "冬弥",
    "Tsukasa": "司", "Emu": "笑梦", "Nene": "宁宁", "Rui": "类",
    "Kanade": "奏", "Mafuyu": "真冬", "Mafyu": "真冬", "Ena": "绘名", "Mizuki": "瑞希",
    "プロジェクトセカイ": "世界计划",
    "プロジェクトセカイ カラフルステージ！": "世界计划 缤纷舞台！",
    "Project SEKAI COLORFUL STAGE!": "世界计划 缤纷舞台！",
    "25時、ナイトコードで。": "25时，在Nightcord。",
    "ニーゴ": "25时，在Nightcord。",
    "暁山瑞希": "晓山瑞希", "東雲絵名": "东云绘名", "みずえな": "瑞希×绘名",
    "Killing": "杀人", "Cooking": "烹饪", "Corpses": "尸体",
    "Blood and Violence": "血腥暴力", "Yandere": "病娇",
    "Angst": "伤感", "Alternate Universe - Canon Divergence": "平行宇宙 - 偏离原作",
    "Language of Flowers": "花语", "Unreliable Narrator": "不可靠叙述者",
    "Character Study": "角色研究", "Other Additional Tags to Be Added": "将添加其他附加标签",
    "Akiyama Mizuki-centric": "晓山瑞希中心", "Plushies": "毛绒玩具",
    "Gift Giving": "送礼", "Mutual Pining": "双向暗恋",
    "Emotional Hurt/Comfort": "情感伤害/安慰",
    "She/Her Pronouns for Akiyama Mizuki": "晓山瑞希使用她/她的代词",
    "Shinonome Ena Loves Akiyama Mizuki": "东云绘名爱着晓山瑞希",
    "MizuEna Week": "瑞绘周", "Minori Plushie": "实乃理玩偶",
}

FIELD_LABELS = {
    "Title": "\u6807\u9898", "Fandom": "\u539f\u4f5c", "Relationships": "\u5173\u7cfb",
    "Characters": "\u4eba\u7269", "Tags": "\u6807\u7b7e", "Summary": "\u7b80\u4ecb",
}


# Summaries come from user-authored HTML and are not trustworthy model input:
# Pixiv in particular may include <br>, links, emoji, very long repeated
# strings, or malformed markup. Keep the source message untouched, but feed a
# small, plain-text version to NLLB so one bad summary cannot exhaust GPU
# memory or produce an enormous repeated translation.
# TranslateGemma can emit EOS early on a single long paragraph.  Keep
# sentence-aware chunks comfortably below that threshold; chunks still share
# one padded batch, so this does not add one model load per sentence.
_SUMMARY_CHUNK_CHARS = 220
_SUMMARY_MAX_CHARS = 1800
_TRANSLATION_CACHE_SIZE = 512


class _RemoteTranslationError(RuntimeError):
    def __init__(self, provider: str, message: str, *, quota: bool = False) -> None:
        super().__init__(message)
        self.provider = provider
        self.quota = quota


def _translation_max_new_tokens(source: str) -> int:
    """Choose a bounded generation budget for one short translation field.

    A fixed 512-token budget makes Gemma3 generation noticeably slower even
    when it stops after a short title or summary.  Keep enough headroom for
    Chinese output while avoiding an unnecessarily large KV-cache allocation.
    """
    return max(96, min(384, len(source) + 96))


_TAG_NUMBER_RE = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)*(?![A-Za-z])")


def _tag_number_tokens(value: str) -> list[str]:
    """Return numeric tokens that must survive tag translation unchanged."""
    return _TAG_NUMBER_RE.findall(str(value or ""))


def _clean_tag_translation(source: str, translated: str) -> str:
    """Validate one model-translated tag without allowing tag hallucinations.

    A tag is an atomic value.  TranslateGemma occasionally returns a numbered
    list, several tags joined together, or placeholder remnants when it is
    given a whole tag list.  Those outputs are less useful than the original
    tag, so reject them and let the caller fall back to ``source``.
    """
    original = str(source or "").strip()
    value = _clean_translation_text(translated).strip()
    if not value:
        return ""
    value = re.sub(r"^(?:tags?|标签)\s*[:：]\s*", "", value, flags=re.IGNORECASE)
    value = re.sub(r"^\s*(?:[-*•]|\d+[.)、:：])\s*", "", value)
    # A single input tag must not turn into a list or retain a model
    # placeholder such as N3.  Semicolons are especially common hallucinated
    # separators in the old whole-list path.
    if any(separator in value for separator in (";", "；", "\n", " / ", "｜")):
        return ""
    if re.search(r"\bN\d+\b", value, flags=re.IGNORECASE):
        return ""
    if _tag_number_tokens(original) != _tag_number_tokens(value):
        return ""
    if not re.search(r"[^\W\d_]", value, flags=re.UNICODE):
        return ""
    return value


def _clean_translation_text(value: str) -> str:
    value = str(value or "")
    value = unescape(value)
    value = re.sub(r"<br\s*/?>", " ", value, flags=re.IGNORECASE)
    # Keep anchor text, but do not send href/query strings to the translator.
    value = re.sub(r"<a\b[^>]*>(.*?)</a\s*>", r" \1 ", value, flags=re.IGNORECASE | re.DOTALL)
    value = re.sub(r"<[^>]+>", "", value)
    value = unescape(value)
    # URLs are already present as a separate link in the notification. They
    # are not prose and often cause NLLB to emit broken URL-like garbage.
    value = re.sub(r"https?://\S+|www\.\S+", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"[ \t\f\r]+", " ", value)
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.strip()


def _is_repetitive_summary(value: str) -> bool:
    compact = re.sub(r"\s+", "", value)
    if len(compact) < 500:
        return False
    sample = compact[:4000]
    if re.search(r"(.)\1{39,}", sample):
        return True
    # Catch repeated words/phrases without using an unbounded regex.
    for size in (12, 20, 30, 40):
        if len(sample) < size * 8:
            continue
        for start in range(0, min(size, len(sample) - size)):
            block = sample[start : start + size]
            occurrences = sample.count(block) if block else 0
            if occurrences >= 8 and occurrences * size / len(sample) >= 0.55:
                return True
    return False


def _is_bad_translation_output(value: str) -> bool:
    """Reject common NLLB hallucination loops before they reach QQ."""
    compact = re.sub(r"\s+", "", value)
    if not compact:
        return True
    if "\ufffd" in compact or "�" in compact:
        return True
    # Short outputs can still contain a tight repetition loop even though the
    # long-summary guard intentionally ignores inputs under 500 characters.
    if len(compact) >= 20 and re.search(r"(.)\1{7,}", compact):
        return True
    for size in (2, 3, 4, 5, 8, 12, 20):
        if len(compact) < size * 5:
            continue
        for start in range(0, min(size, len(compact) - size)):
            block = compact[start : start + size]
            occurrences = compact.count(block) if block else 0
            if occurrences >= 5 and occurrences * size / len(compact) >= 0.45:
                return True
    return False


def _detect_source_language(value: str) -> str:
    """Use script evidence before langdetect for short/mixed Pixiv text."""
    if sum("\u3040" <= char <= "\u30ff" for char in value) >= 2:
        return "ja"
    if sum("\uac00" <= char <= "\ud7a3" for char in value) >= 2:
        return "ko"
    try:
        return detect(value)
    except Exception:
        return "en"


def _summary_chunks(value: str) -> list[str]:
    value = value[:_SUMMARY_MAX_CHARS]
    chunks: list[str] = []
    current = ""
    for paragraph in re.split(r"\n+", value):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        # Prefer sentence boundaries, then use a hard cap for unpunctuated
        # Japanese/Chinese or pasted repeated text.
        pieces = [part.strip() for part in re.split(r"(?<=[.!?。！？])\s+", paragraph) if part.strip()]
        for piece in pieces or [paragraph]:
            while len(piece) > _SUMMARY_CHUNK_CHARS:
                if current:
                    chunks.append(current)
                    current = ""
                chunks.append(piece[:_SUMMARY_CHUNK_CHARS])
                piece = piece[_SUMMARY_CHUNK_CHARS:]
            if not piece:
                continue
            if current and len(current) + 1 + len(piece) > _SUMMARY_CHUNK_CHARS:
                chunks.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()
    if current:
        chunks.append(current)
    return chunks


class LocalTranslator:
    langs = {"en": "eng_Latn", "ja": "jpn_Jpan", "ko": "kor_Hang", "fr": "fra_Latn", "de": "deu_Latn", "es": "spa_Latn", "it": "ita_Latn", "pt": "por_Latn", "ru": "rus_Cyrl", "uk": "ukr_Cyrl", "nl": "nld_Latn", "pl": "pol_Latn", "tr": "tur_Latn", "id": "ind_Latn", "vi": "vie_Latn", "th": "tha_Thai", "ar": "arb_Arab", "hi": "hin_Deva"}

    def __init__(
        self,
        model_dir: Path,
        glossary_path: Path,
        *,
        backend: str = "auto",
        local_backend: str = "nllb",
        quantization: str = "4bit",
        torchao_group_size: int = 32,
        proxy_url: str | None = None,
        deepl_api_key: str | None = None,
        azure_api_key: str | None = None,
        azure_region: str | None = None,
        azure_endpoint: str = "https://api.cognitive.microsofttranslator.com",
        remote_timeout: float = 15.0,
        idle_unload_seconds: float = 600.0,
    ) -> None:
        backend = backend.strip().lower().replace("-", "")
        local_backend = local_backend.strip().lower().replace("-", "")
        if backend not in {"auto", "deepl", "azure", "nllb", "translategemma"}:
            raise ValueError("AO3_TRANSLATION_BACKEND must be auto, deepl, azure, nllb, or translategemma")
        if local_backend not in {"nllb", "translategemma"}:
            raise ValueError("AO3_TRANSLATION_LOCAL_BACKEND must be nllb or translategemma")
        self.model_dir, self.glossary_path = model_dir, glossary_path
        self.backend = backend
        self.local_backend = backend if backend in {"nllb", "translategemma"} else local_backend
        self.quantization = quantization.strip().lower()
        self.proxy_url = proxy_url or None
        self.deepl_api_key = (deepl_api_key or "").strip() or None
        self.azure_api_key = (azure_api_key or "").strip() or None
        self.azure_region = (azure_region or "").strip() or None
        self.azure_endpoint = azure_endpoint.rstrip("/")
        self.remote_timeout = max(1.0, float(remote_timeout))
        self.idle_unload_seconds = max(0.0, float(idle_unload_seconds))
        self._remote_clients: dict[str, httpx.Client] = {}
        self._remote_client_lock = threading.Lock()
        self._remote_disabled: dict[str, str] = {}
        self._remote_cooldowns: dict[str, float] = {}
        self._remote_order = self._build_remote_order(backend)
        if torchao_group_size <= 0:
            raise ValueError("AO3_TRANSLATION_TORCHAO_GROUP_SIZE must be positive")
        if self.quantization in {"torchao", "torchao-int4", "int4-weight-only"} and torchao_group_size not in {32, 64, 128, 256}:
            raise ValueError("AO3_TRANSLATION_TORCHAO_GROUP_SIZE must be 32, 64, 128, or 256 for CUDA int4")
        self.torchao_group_size = torchao_group_size
        # Gemma3/TranslateGemma currently emits NaN logits when loaded through
        # the Transformers bitsandbytes 4/8-bit path (the symptom is an empty
        # translation made entirely of pad tokens).  Prefer TorchAO's
        # weight-only int4 path when explicitly requested; the legacy
        # bitsandbytes aliases fall back to a supported bf16 load instead.
        if self.backend == "translategemma" and self.quantization in {"4bit", "8bit", "auto"}:
            logger.warning("TranslateGemma bitsandbytes quantization is unstable; falling back to bf16")
            self.quantization = "bf16"
        self._lock = threading.Lock()
        self._trace = threading.local()
        self._cache_lock = threading.Lock()
        self._translation_cache: OrderedDict[str, str] = OrderedDict()
        self._tokenizer = self._model = None
        self._processor = None
        self._torch = None
        self._local_device = "cpu"
        self._model_last_used = 0.0
        self._idle_timer: threading.Timer | None = None
        self.glossary: dict[str, str] = json.loads(glossary_path.read_text(encoding="utf-8"))
        self.glossary.update(SHORT_GLOSSARY)
        tag_map_path = glossary_path.with_name("tag_map.json")
        if tag_map_path.exists():
            self.glossary.update(json.loads(tag_map_path.read_text(encoding="utf-8")))
        # AO3 commonly uses family-name-first while prose and Pixiv tags may
        # use the English given-name-first spelling. Support both without
        # duplicating every entry in the maintained glossary file.
        for original, chinese in list(self.glossary.items()):
            words = original.split()
            if len(words) == 2 and all(word.isascii() and word.isalpha() for word in words):
                self.glossary.setdefault(f"{words[1]} {words[0]}", chinese)

    @staticmethod
    def _build_remote_order(backend: str) -> tuple[str, ...]:
        if backend == "auto" or backend == "deepl":
            return ("deepl", "azure")
        if backend == "azure":
            return ("azure", "deepl")
        return ()

    def _remote_client(self, provider: str) -> httpx.Client:
        with self._remote_client_lock:
            client = self._remote_clients.get(provider)
            if client is None:
                kwargs: dict[str, object] = {
                    "timeout": httpx.Timeout(self.remote_timeout),
                    "trust_env": False,
                }
                if self.proxy_url:
                    kwargs["proxy"] = self.proxy_url
                client = httpx.Client(**kwargs)
                self._remote_clients[provider] = client
            return client

    def close(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()
        with self._remote_client_lock:
            clients = list(self._remote_clients.values())
            self._remote_clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception:
                logger.debug("Closing translation API client failed", exc_info=True)
        # Do not leave a local model in VRAM when the application is stopping.
        if hasattr(self, "_lock"):
            with self._lock:
                self._unload_local_model_locked(reason="service stopping")

    def _touch_local_model(self) -> None:
        """Record local-model use and arm/reset the idle VRAM release timer."""
        if self.idle_unload_seconds <= 0 or self._model is None:
            return
        self._model_last_used = time.monotonic()
        old_timer = self._idle_timer
        if old_timer is not None:
            old_timer.cancel()
        timer = threading.Timer(self.idle_unload_seconds, self._idle_unload_callback)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _idle_unload_callback(self) -> None:
        """Release the local model once it has been idle for the configured time."""
        if self.idle_unload_seconds <= 0:
            return
        # The callback must never interrupt an active generation. If the model
        # lock is busy, try again shortly after the current request completes.
        if not self._lock.acquire(timeout=0.25):
            timer = threading.Timer(1.0, self._idle_unload_callback)
            timer.daemon = True
            self._idle_timer = timer
            timer.start()
            return
        try:
            if self._model is None:
                self._idle_timer = None
                return
            idle = time.monotonic() - self._model_last_used
            if idle < self.idle_unload_seconds:
                timer = threading.Timer(self.idle_unload_seconds - idle, self._idle_unload_callback)
                timer.daemon = True
                self._idle_timer = timer
                timer.start()
                return
            self._unload_local_model_locked(reason=f"idle for {idle:.1f}s")
            self._idle_timer = None
        finally:
            self._lock.release()

    def _unload_local_model_locked(self, *, reason: str) -> None:
        model = getattr(self, "_model", None)
        if model is None:
            return
        self._model = None
        self._model_last_used = 0.0
        try:
            import gc

            del model
            gc.collect()
            if self._torch is not None and self._torch.cuda.is_available():
                self._torch.cuda.empty_cache()
                try:
                    self._torch.cuda.ipc_collect()
                except Exception:
                    pass
        finally:
            logger.info("Local translation model unloaded (%s); CUDA cache cleared", reason)

    def _remote_is_available(self, provider: str) -> bool:
        if provider in self._remote_disabled:
            return False
        cooldown = self._remote_cooldowns.get(provider, 0.0)
        if cooldown and cooldown > time.monotonic():
            return False
        if cooldown:
            self._remote_cooldowns.pop(provider, None)
        return (provider == "deepl" and self.deepl_api_key is not None) or (
            provider == "azure" and self.azure_api_key is not None
        )

    def _disable_remote(self, provider: str, reason: str, *, cooldown: float | None = None) -> None:
        if cooldown is None:
            self._remote_disabled[provider] = reason
            logger.warning("Translation provider %s disabled for this process: %s", provider, reason)
        else:
            self._remote_cooldowns[provider] = time.monotonic() + cooldown
            logger.warning("Translation provider %s cooling down for %.0fs: %s", provider, cooldown, reason)

    @staticmethod
    def _remote_language(language: str) -> str | None:
        language = language.split("-", 1)[0].strip().lower()
        # DeepL uses ISO-639-1 codes in uppercase; Azure accepts the same
        # short code for these source languages.
        return language if re.fullmatch(r"[a-z]{2}", language) else None

    def _translate_remote(self, source: str, language: str, names: dict[str, str]) -> str | None:
        if not getattr(self, "_remote_order", ()) or not source.strip():
            return None
        source_lang = self._remote_language(language)
        for provider in self._remote_order:
            if not self._remote_is_available(provider):
                continue
            try:
                if provider == "deepl":
                    result = self._translate_deepl(source, source_lang)
                else:
                    result = self._translate_azure(source, source_lang)
                result = self._restore_placeholders(result, names)
                if result and not _is_bad_translation_output(result):
                    logger.debug("Translation provider %s succeeded chars=%d", provider, len(source))
                    return result
                logger.warning("Translation provider %s returned unusable output; trying fallback", provider)
            except _RemoteTranslationError as exc:
                logger.warning("Translation provider %s failed: %s", provider, exc)
                if exc.quota:
                    self._disable_remote(provider, "quota exhausted")
            except Exception:
                logger.warning("Translation provider %s request failed; trying fallback", provider, exc_info=True)
        return None

    def _translate_deepl(self, source: str, source_lang: str | None) -> str:
        if not self.deepl_api_key:
            raise _RemoteTranslationError("deepl", "API key is not configured")
        # DeepL's text API does not accept every langdetect result.  Let Azure
        # or the local model handle unsupported languages instead of guessing.
        supported = {"ar", "bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr", "he", "hu", "id", "it", "ja", "ko", "lt", "lv", "nb", "nl", "pl", "pt", "ro", "ru", "sk", "sl", "sv", "th", "tr", "uk", "vi", "zh"}
        if source_lang and source_lang not in supported:
            raise _RemoteTranslationError("deepl", f"unsupported source language: {source_lang}")
        data: dict[str, object] = {"text": [source], "target_lang": "ZH"}
        if source_lang:
            data["source_lang"] = source_lang.upper()
        response = self._remote_client("deepl").post(
            "https://api-free.deepl.com/v2/translate",
            headers={"Authorization": f"DeepL-Auth-Key {self.deepl_api_key}"},
            json=data,
        )
        if response.status_code == 456:
            raise _RemoteTranslationError("deepl", "quota exceeded", quota=True)
        if response.status_code in {401, 403}:
            raise _RemoteTranslationError("deepl", f"authentication rejected ({response.status_code})", quota=True)
        if response.status_code >= 400:
            raise _RemoteTranslationError("deepl", f"HTTP {response.status_code}: {response.text[:240]}")
        payload = response.json()
        translations = payload.get("translations") if isinstance(payload, dict) else None
        if not isinstance(translations, list) or not translations or not isinstance(translations[0], dict):
            raise _RemoteTranslationError("deepl", "response did not contain translations")
        return str(translations[0].get("text") or "").strip()

    def _translate_azure(self, source: str, source_lang: str | None) -> str:
        if not self.azure_api_key:
            raise _RemoteTranslationError("azure", "API key is not configured")
        params = {"api-version": "3.0", "to": "zh-Hans"}
        if source_lang:
            params["from"] = source_lang
        url = f"{self.azure_endpoint}/translate?{urlencode(params)}"
        headers = {
            "Ocp-Apim-Subscription-Key": self.azure_api_key,
            "Content-Type": "application/json",
        }
        if self.azure_region:
            headers["Ocp-Apim-Subscription-Region"] = self.azure_region
        response = self._remote_client("azure").post(url, headers=headers, json=[{"Text": source}])
        body = response.text[:500]
        if response.status_code in {401, 403}:
            try:
                error_code = str(response.json().get("error", {}).get("code", ""))
            except Exception:
                error_code = ""
            quota = response.status_code == 403 and error_code in {"403001", ""}
            raise _RemoteTranslationError("azure", f"authorization/quota rejected ({response.status_code}): {body}", quota=quota)
        if response.status_code == 429:
            # Azure uses 429 for both rate and quota limits. Avoid hammering it
            # for a short period, while allowing a later poll cycle to retry.
            self._disable_remote("azure", "rate or quota limit", cooldown=300.0)
            raise _RemoteTranslationError("azure", f"rate or quota limited: {body}")
        if response.status_code >= 400:
            raise _RemoteTranslationError("azure", f"HTTP {response.status_code}: {body}")
        payload = response.json()
        try:
            return str(payload[0]["translations"][0]["text"]).strip()
        except (IndexError, KeyError, TypeError) as exc:
            raise _RemoteTranslationError("azure", "response did not contain translations") from exc

    def translate(self, text: str, *, trace_id: str | None = None) -> str:
        """Translate fields independently so a message card keeps its layout."""
        if self.backend == "translategemma":
            return self.translate_many([text], trace_id=trace_id)[0]
        text = _clean_translation_text(text)
        cached = self._cache_get(text)
        if cached is not None:
            return cached
        lines = text.splitlines()
        if len(lines) > 1:
            translated_lines = []
            for line in lines:
                if line.strip():
                    translated = self._translate_one(line)
                    if translated:
                        translated_lines.append(translated)
            result = "\n".join(translated_lines)
        else:
            result = self._translate_one(text)
        self._cache_set(text, result)
        return result

    def translate_many(self, texts: list[str], *, trace_id: str | None = None) -> list[str]:
        """Translate several notification cards while preserving each card's layout.

        TranslateGemma's processor supports a padded batch.  We collect only
        model-backed fields (usually one title and one summary per card), run
        them in batches, then put every result back into its original line and
        card slot.  Metadata fields continue to use the glossary-only path.
        """
        previous_trace = getattr(self._trace, "trace_id", None)
        self._trace.trace_id = trace_id
        started = time.perf_counter()
        try:
            if self.backend != "translategemma":
                result = [self.translate(text) for text in texts]
                logger.info(
                    "Translation batch completed trace=%s backend=%s count=%d elapsed=%.2fs",
                    trace_id,
                    self.backend,
                    len(texts),
                    time.perf_counter() - started,
                )
                return result
            cleaned = [_clean_translation_text(text) for text in texts]
            results: list[str | None] = [None] * len(cleaned)
            pending: list[dict[str, object]] = []
            slots_by_index: dict[int, list[dict[str, object]]] = {}
            cached_count = 0
            collect_started = time.perf_counter()
            for index, text in enumerate(cleaned):
                cached = self._cache_get(text)
                if cached is not None:
                    results[index] = cached
                    cached_count += 1
                    continue
                slots = self._collect_gemma_slots(text, pending)
                slots_by_index[index] = slots
            collect_elapsed = time.perf_counter() - collect_started
            logger.info(
                "Translation batch prepared trace=%s count=%d cached=%d pending=%d collect=%.2fs",
                trace_id,
                len(texts),
                cached_count,
                len(pending),
                collect_elapsed,
            )
            self._run_gemma_batches(pending)
            render_started = time.perf_counter()
            for index, slots in slots_by_index.items():
                result = self._render_gemma_slots(slots)
                results[index] = result
                self._cache_set(cleaned[index], result)
            logger.info(
                "Translation batch completed trace=%s backend=%s count=%d pending=%d render=%.2fs elapsed=%.2fs",
                trace_id,
                self.backend,
                len(texts),
                len(pending),
                time.perf_counter() - render_started,
                time.perf_counter() - started,
            )
            return [result or "" for result in results]
        finally:
            self._trace.trace_id = previous_trace

    def _collect_gemma_slots(self, text: str, pending: list[dict[str, object]]) -> list[dict[str, object]]:
        slots: list[dict[str, object]] = []
        for line in text.splitlines():
            if not line.strip():
                continue
            label, separator, value = line.partition(": ")
            if not separator or label not in {"Title", "Summary"}:
                if separator and label == "Tags":
                    # Tags are atomic values.  Translate each unknown tag as
                    # its own batch item so the model cannot reorder, merge,
                    # or invent people/numbers across neighboring tags.
                    slot: dict[str, object] = {
                        "kind": "field",
                        "label": label,
                        "value": value,
                        "parts": [],
                    }
                    slots.append(slot)
                    parts = slot["parts"]
                    assert isinstance(parts, list)
                    for raw_tag in (part.strip() for part in value.split(";") if part.strip()):
                        prepared = self._prepare_gemma_input(raw_tag)
                        if prepared is None:
                            # An unusual/unmapped tag is safer unchanged than
                            # sending the entire list through the model.
                            parts.append(raw_tag)
                            continue
                        source, source_lang, names, direct = prepared
                        if direct is not None:
                            parts.append(direct)
                            continue
                        parts.append(None)
                        pending.append({
                            "source": source,
                            "source_lang": source_lang,
                            "names": names,
                            "parts": parts,
                            "position": len(parts) - 1,
                            "kind": "tag",
                            "original": raw_tag,
                        })
                    continue
                translated = self._translate_one(line)
                if translated:
                    slots.append({"kind": "fixed", "text": translated})
                continue
            value = _clean_translation_text(value)
            slot: dict[str, object] = {"kind": "field", "label": label, "value": value, "parts": []}
            slots.append(slot)
            parts = slot["parts"]
            assert isinstance(parts, list)
            if not value or (label == "Summary" and _is_repetitive_summary(value)):
                continue
            chunks = _summary_chunks(value) if label == "Summary" else [value]
            for chunk in chunks:
                prepared = self._prepare_gemma_input(chunk)
                if prepared is None:
                    # Keep the existing special-case behavior for unusual
                    # fields that should not be sent through a batch.
                    slot["fallback"] = self._translate_one(f"{label}: {value}")
                    parts.clear()
                    break
                source, source_lang, names, direct = prepared
                if direct is not None:
                    parts.append(direct)
                    continue
                parts.append(None)
                pending.append({
                    "source": source,
                    "source_lang": source_lang,
                    "names": names,
                    "parts": parts,
                    "position": len(parts) - 1,
                })
        return slots

    def _render_gemma_slots(self, slots: list[dict[str, object]]) -> str:
        rendered: list[str] = []
        for slot in slots:
            if slot.get("kind") == "fixed":
                text = str(slot.get("text") or "")
                if text:
                    rendered.append(text)
                continue
            fallback = str(slot.get("fallback") or "")
            if fallback:
                rendered.append(fallback)
                continue
            label = str(slot.get("label") or "")
            value = str(slot.get("value") or "")
            parts = [str(part).strip() for part in slot.get("parts", []) if part]
            if label == "Tags":
                # Preserve order but remove exact duplicates introduced by
                # aliases such as a tag appearing in both source spellings.
                parts = list(dict.fromkeys(part for part in parts if part))
                translated = "; ".join(parts).strip()
            else:
                translated = " ".join(part for part in parts if part).strip()
            if label == "Title":
                expected = [chinese for original, chinese in self.glossary.items()
                            if original.isascii() and re.search(rf"(?<!\\w){re.escape(original)}(?!\\w)", value, flags=re.IGNORECASE)]
                missing = list(dict.fromkeys(name for name in expected if name not in translated))
                if missing:
                    translated = "、".join(missing) + "，" + translated
            if translated:
                rendered.append(f"{FIELD_LABELS[label]}：{translated}")
        return "\n".join(rendered)

    def _prepare_gemma_input(self, text: str) -> tuple[str, str, dict[str, str], str | None] | None:
        if not text or not text.strip():
            return "", "en", {}, ""
        source, names = self._replace_names_with_placeholders(text)
        # If an unmapped spelling of a protected fandom remains, retain the
        # old glossary-only fallback.  Mapped spellings are already replaced
        # with placeholders and can safely share a model batch with unknown
        # tags.
        if not names and ("プロジェクトセカイ" in text or "Project SEKAI COLORFUL STAGE!" in text):
            return None
        residual = "".join(source.split())
        if all("\u4e00" <= char <= "\u9fff" or char.isdigit() or char in "NX：:；;、/|-!?（）()[]" for char in residual):
            for placeholder, chinese in names.items():
                source = source.replace(placeholder, chinese)
            return source, "zh", names, source
        # Ratings and other short code-like tags (R-18/R18/3P/2026) are not
        # prose.  Keep them byte-for-byte instead of asking the model to invent a
        # translation or alter their digits.
        if re.fullmatch(r"(?:[A-Za-z]{1,8}[-_/]?\d+|\d+[A-Za-z]{1,8})", text.strip()):
            return text.strip(), "en", names, text.strip()
        language = _detect_source_language(source).split("-", 1)[0].lower()
        return source, language, names, None

    def _run_gemma_batches(self, pending: list[dict[str, object]]) -> None:
        if not pending:
            return
        # Keep memory bounded when a recent command contains many works.
        total_batches = (len(pending) + 7) // 8
        for batch_index, start in enumerate(range(0, len(pending), 8), start=1):
            self._run_gemma_batch(
                pending[start : start + 8],
                batch_index=batch_index,
                total_batches=total_batches,
            )

    def _run_gemma_batch(
        self,
        pending: list[dict[str, object]],
        *,
        batch_index: int = 1,
        total_batches: int = 1,
    ) -> None:
        trace_id = getattr(self._trace, "trace_id", None)
        lock_started = time.perf_counter()
        self._lock.acquire()
        lock_wait = time.perf_counter() - lock_started
        batch_started = time.perf_counter()
        try:
            load_started = time.perf_counter()
            was_loaded = self._model is not None
            self._load()
            load_elapsed = time.perf_counter() - load_started
            self._touch_local_model()
            messages = [[{
                "role": "user",
                "content": [{
                    "type": "text",
                    "source_lang_code": str(item["source_lang"]),
                    "target_lang_code": "zh",
                    "text": str(item["source"]),
                }],
            }] for item in pending]
            preprocess_started = time.perf_counter()
            inputs = self._processor.apply_chat_template(
                messages,
                tokenize=True,
                add_generation_prompt=True,
                return_dict=True,
                return_tensors="pt",
                padding=True,
            )
            device = next(self._model.parameters()).device
            inputs = inputs.to(device)
            input_length = inputs["input_ids"].shape[-1]
            generation_kwargs = {
                "do_sample": False,
                "max_new_tokens": max(_translation_max_new_tokens(str(item["source"])) for item in pending),
                "cache_implementation": "dynamic",
            }
            preprocess_elapsed = time.perf_counter() - preprocess_started
            max_new_tokens = int(generation_kwargs["max_new_tokens"])
            source_chars = sum(len(str(item["source"])) for item in pending)
            logger.info(
                "TranslateGemma batch ready trace=%s batch=%d/%d size=%d input_tokens=%d max_new_tokens=%d source_chars=%d lock_wait=%.2fs load=%.2fs loaded_before=%s preprocess=%.2fs",
                trace_id,
                batch_index,
                total_batches,
                len(pending),
                input_length,
                max_new_tokens,
                source_chars,
                lock_wait,
                load_elapsed,
                was_loaded,
                preprocess_elapsed,
            )
            self._synchronize_cuda(device)
            generate_started = time.perf_counter()
            used_fallback = False
            with self._torch.inference_mode():
                try:
                    output = self._model.generate(**inputs, **generation_kwargs)
                except (TypeError, ValueError):
                    generation_kwargs.pop("cache_implementation", None)
                    used_fallback = True
                    output = self._model.generate(**inputs, **generation_kwargs)
            self._synchronize_cuda(device)
            generate_elapsed = time.perf_counter() - generate_started
            decode_started = time.perf_counter()
            for index, item in enumerate(pending):
                result = self._processor.decode(output[index][input_length:], skip_special_tokens=True).strip()
                names = item["names"]
                assert isinstance(names, dict)
                for placeholder, chinese in names.items():
                    result = result.replace(placeholder, chinese)
                if item.get("kind") == "tag":
                    # Never let a malformed tag translation replace the
                    # original.  The source tag is always preferable to an
                    # invented character name or unexplained number.
                    result = _clean_tag_translation(str(item.get("original") or ""), result)
                    if not result:
                        result = str(item.get("original") or "")
                elif _is_bad_translation_output(result):
                    result = ""
                parts = item["parts"]
                position = int(item["position"])
                assert isinstance(parts, list)
                parts[position] = result
            decode_elapsed = time.perf_counter() - decode_started
            memory_allocated = memory_reserved = 0.0
            if self._torch is not None and self._torch.cuda.is_available():
                memory_allocated = self._torch.cuda.memory_allocated() / 1024**2
                memory_reserved = self._torch.cuda.memory_reserved() / 1024**2
            logger.info(
                "TranslateGemma batch completed trace=%s batch=%d/%d size=%d lock_wait=%.2fs generate=%.2fs decode=%.2fs total=%.2fs fallback=%s cuda_allocated=%.1fMiB cuda_reserved=%.1fMiB",
                trace_id,
                batch_index,
                total_batches,
                len(pending),
                lock_wait,
                generate_elapsed,
                decode_elapsed,
                time.perf_counter() - batch_started,
                used_fallback,
                memory_allocated,
                memory_reserved,
            )
            self._touch_local_model()
        finally:
            self._lock.release()

    def _synchronize_cuda(self, device: object) -> None:
        """Make GPU timing include queued CUDA work, without breaking CPU runs."""
        if self._torch is None or not self._torch.cuda.is_available():
            return
        try:
            self._torch.cuda.synchronize(device)
        except Exception:
            # Timing must never make an optional translation fail.
            logger.debug("CUDA synchronize for translation timing failed", exc_info=True)

    def _cache_get(self, source: str) -> str | None:
        with self._cache_lock:
            value = self._translation_cache.get(source)
            if value is not None:
                self._translation_cache.move_to_end(source)
            return value

    def _cache_set(self, source: str, translated: str) -> None:
        with self._cache_lock:
            self._translation_cache[source] = translated
            self._translation_cache.move_to_end(source)
            while len(self._translation_cache) > _TRANSLATION_CACHE_SIZE:
                self._translation_cache.popitem(last=False)

    def _translate_one(self, text: str) -> str:
        label, separator, value = text.partition(": ")
        if separator and label in FIELD_LABELS:
            if label == "Summary":
                value = _clean_translation_text(value)
                if not value or _is_repetitive_summary(value):
                    # The original summary remains in the notification. A
                    # pathological summary is deliberately omitted from the
                    # translated block instead of sending model garbage.
                    return ""
                translated_parts = [self._translate_one(chunk) for chunk in _summary_chunks(value)]
                translated = " ".join(part for part in translated_parts if part).strip()
                return f"{FIELD_LABELS[label]}\uff1a{translated}" if translated else ""
            if label == "Fandom" and ("\u30d7\u30ed\u30b8\u30a7\u30af\u30c8\u30bb\u30ab\u30a4" in value or "Project SEKAI COLORFUL STAGE!" in value):
                return "\u539f\u4f5c\uff1a\u4e16\u754c\u8ba1\u5212 \u7f24\u7eb7\u821e\u53f0\uff01\uff08\u7535\u5b50\u6e38\u620f\uff09"
            if label == "Tags":
                tags: list[str] = []
                for raw_tag in (tag.strip() for tag in value.split(";") if tag.strip()):
                    translated_tag = self._translate_one(raw_tag)
                    tags.append(translated_tag or raw_tag)
                return f"{FIELD_LABELS[label]}\uff1a" + "; ".join(dict.fromkeys(tags))
            if label in {"Relationships", "Characters"}:
                parts: list[str] = []
                for raw_part in (part.strip() for part in value.split(";") if part.strip()):
                    translated_part = self._translate_one(raw_part)
                    parts.append(translated_part or raw_part)
                return f"{FIELD_LABELS[label]}\uff1a" + "; ".join(dict.fromkeys(parts))
            translated = self._translate_one(value)
            if label == "Title":
                # Some NLLB decodes drop a placeholder when it is the very
                # first token of a title. Keep the protected character visible.
                expected = [chinese for original, chinese in self.glossary.items()
                            if original.isascii() and re.search(rf"(?<!\\w){re.escape(original)}(?!\\w)", value, flags=re.IGNORECASE)]
                missing = list(dict.fromkeys(name for name in expected if name not in translated))
                if missing:
                    translated = "、".join(missing) + "，" + translated
            return f"{FIELD_LABELS[label]}\uff1a{translated}" if translated else ""
        if "プロジェクトセカイ" in text or "Project SEKAI COLORFUL STAGE!" in text:
            return "原作：世界计划 缤纷舞台！（电子游戏）"
        if not text or not text.strip() or all("\u4e00" <= char <= "\u9fff" or char.isspace() or char in "，。！？、/·-" for char in text):
            return ""
        # NLLB often transliterates a Chinese name embedded in foreign input.
        # Compact neutral placeholders survive its tokenizer much more reliably;
        # restore the glossary only after decoding.
        # NLLB may emit EOS after two Japanese sentences. Translate sentence
        # by sentence so a short Pixiv summary does not lose its ending.
        # NLLB benefits from sentence-sized requests because it may emit EOS
        # after the second Japanese sentence. TranslateGemma is instruction
        # tuned for paragraph translation; splitting it here would multiply
        # expensive GPU/CPU-offloaded generation calls for one summary.
        if (getattr(self, "local_backend", "nllb") != "translategemma" and "\u3002" in text
                and sum("\u3040" <= char <= "\u30ff" for char in text) >= 2):
            sentences = [part.strip() for part in re.findall(r"[^。！？]+[。！？]?", text) if part.strip()]
            if len(sentences) > 1:
                return "".join(self._translate_one(sentence) for sentence in sentences)
        source, names = self._replace_names_with_placeholders(text)
        residual = "".join(source.split())
        if all("\u4e00" <= char <= "\u9fff" or char.isdigit() or char in "NX：:；;、/|-!?（）()[]" for char in residual):
            for placeholder, chinese in names.items():
                source = source.replace(placeholder, chinese)
            return source
        language = _detect_source_language(source)
        language = language.split("-", 1)[0].lower()
        source_lang = self.langs.get(language, "eng_Latn")
        try:
            trace_id = getattr(self._trace, "trace_id", None)
            single_started = time.perf_counter()
            remote_result = self._translate_remote(source, language, names)
            if remote_result is not None:
                result = remote_result
                logger.info(
                    "Translation single completed trace=%s backend=remote chars=%d total=%.2fs",
                    trace_id,
                    len(source),
                    time.perf_counter() - single_started,
                )
                return result
            lock_started = time.perf_counter()
            self._lock.acquire()
            lock_wait = time.perf_counter() - lock_started
            try:
                load_started = time.perf_counter()
                was_loaded = self._model is not None
                self._load()
                load_elapsed = time.perf_counter() - load_started
                self._touch_local_model()
                inference_started = time.perf_counter()
                if self.local_backend == "translategemma":
                    result = self._translate_translategemma(source, language)
                else:
                    result = self._translate_nllb(source, source_lang)
                logger.info(
                    "Translation single completed trace=%s backend=%s chars=%d lock_wait=%.2fs load=%.2fs loaded_before=%s inference=%.2fs total=%.2fs",
                    trace_id,
                    self.backend,
                    len(source),
                    lock_wait,
                    load_elapsed,
                    was_loaded,
                    time.perf_counter() - inference_started,
                    time.perf_counter() - single_started,
                )
                self._touch_local_model()
            finally:
                self._lock.release()
        except Exception:
            # Translation is an optional enhancement. Model/OOM/unsupported
            # language errors must never remove the source notification.
            logger.warning("Translation backend %s failed; sending source only", self.backend, exc_info=True)
            return ""
        for placeholder, chinese in names.items():
            result = result.replace(placeholder, chinese)
        if _is_bad_translation_output(result):
            # Keep the original notification and omit only this optional
            # translation field when the model entered a repetition loop.
            return ""
        return result

    def _load(self) -> None:
        if self._model is not None:
            return
        # These GPU libraries take noticeably longer to import than the bot
        # itself. Import only on the first enabled notification so restart and
        # QQ reconnection stay fast when translation is off (the default).
        load_started = time.perf_counter()
        import torch
        self._torch = torch
        self._local_device = "cuda" if torch.cuda.is_available() else "cpu"
        if self.local_backend == "translategemma":
            from transformers import AutoModelForImageTextToText, AutoProcessor

            logger.info(
                "TranslateGemma dependencies imported elapsed=%.2fs",
                time.perf_counter() - load_started,
            )

            # SDPA uses PyTorch's fused attention kernels on the RTX 4070 and
            # avoids the slower eager attention path.  The fallback below
            # keeps older Transformers builds usable.
            load_kwargs: dict[str, object] = {"device_map": "auto", "attn_implementation": "sdpa"}
            force_cuda_quantized = self.quantization in {
                "torchao-int8", "torchao-int8-weight-only", "int8-weight-only",
                "torchao", "torchao-int4", "int4-weight-only",
            } and torch.cuda.is_available()
            if force_cuda_quantized:
                # Accelerate's automatic map estimates the pre-quantized
                # bf16 checkpoint and can place blocks on CPU even though the
                # quantized model fits comfortably in the 8 GB RTX 4070.
                # That path makes a recent5 request several minutes slower.
                load_kwargs["device_map"] = {"": 0}
            if self.quantization in {"torchao-int8", "torchao-int8-weight-only", "int8-weight-only"}:
                try:
                    import torchao  # noqa: F401
                    from transformers import TorchAoConfig
                    load_kwargs["quantization_config"] = TorchAoConfig("int8_weight_only")
                    load_kwargs["dtype"] = torch.bfloat16
                    logger.info("TranslateGemma TorchAO int8 weight-only enabled")
                except ImportError as exc:
                    raise RuntimeError("TranslateGemma TorchAO int8 requires torchao") from exc
            elif self.quantization in {"torchao", "torchao-int4", "int4-weight-only"}:
                try:
                    import torchao  # noqa: F401
                    from transformers import TorchAoConfig

                    try:
                        import triton
                    except ImportError:
                        logger.warning("Triton is unavailable; TorchAO may use slower fallback kernels on Windows")
                    else:
                        logger.info("Triton acceleration available: %s", getattr(triton, "__version__", "unknown"))

                    load_kwargs["quantization_config"] = TorchAoConfig(
                        "int4_weight_only", group_size=self.torchao_group_size
                    )
                    logger.info("TranslateGemma TorchAO int4 group_size=%d", self.torchao_group_size)
                    # TorchAO int4 weight-only currently expects bf16
                    # activations on CUDA; this keeps the non-quantized
                    # modules numerically aligned with the tested model.
                    load_kwargs["dtype"] = torch.bfloat16
                except ImportError as exc:
                    raise RuntimeError("TranslateGemma TorchAO int4 requires torchao") from exc
            elif self.quantization in {"4bit", "auto"} and torch.cuda.is_available():
                try:
                    import bitsandbytes  # noqa: F401
                    from transformers import BitsAndBytesConfig

                    load_kwargs["quantization_config"] = BitsAndBytesConfig(
                        load_in_4bit=True,
                        bnb_4bit_quant_type="nf4",
                        # Keep the matmul path in fp32 for the Windows
                        # bitsandbytes build.  TranslateGemma's Gemma3
                        # multimodal blocks can otherwise produce NaN logits
                        # with 4-bit fp16/bf16 kernels on some driver builds;
                        # weights remain 4-bit and still fit in VRAM.
                        bnb_4bit_compute_dtype=torch.float32,
                        bnb_4bit_use_double_quant=True,
                    )
                except ImportError:
                    if self.quantization == "4bit":
                        raise RuntimeError("TranslateGemma 4-bit requires bitsandbytes")
                    load_kwargs["torch_dtype"] = torch.bfloat16
            else:
                load_kwargs["torch_dtype"] = (
                    torch.bfloat16 if torch.cuda.is_available() and self.quantization in {"bf16", "bfloat16"}
                    else torch.float16 if torch.cuda.is_available() else torch.float32
                )
            processor_started = time.perf_counter()
            self._processor = AutoProcessor.from_pretrained(self.model_dir)
            logger.info(
                "TranslateGemma processor loaded elapsed=%.2fs",
                time.perf_counter() - processor_started,
            )
            model_started = time.perf_counter()
            try:
                self._model = AutoModelForImageTextToText.from_pretrained(self.model_dir, **load_kwargs).eval()
            except (TypeError, ValueError):
                # SDPA is an optional implementation and may be unavailable
                # with an older Torch/Transformers combination.
                load_kwargs.pop("attn_implementation", None)
                self._model = AutoModelForImageTextToText.from_pretrained(self.model_dir, **load_kwargs).eval()
            logger.info(
                "TranslateGemma model loaded elapsed=%.2fs total=%.2fs",
                time.perf_counter() - model_started,
                time.perf_counter() - load_started,
            )
            logger.info("TranslateGemma device map: %s", getattr(self._model, "hf_device_map", {}))
            if torch.cuda.is_available():
                logger.info("TranslateGemma CUDA memory allocated: %.1f MiB", torch.cuda.memory_allocated() / 1024**2)
            return
        from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

        self._tokenizer = AutoTokenizer.from_pretrained(self.model_dir)
        dtype = torch.float16 if torch.cuda.is_available() else torch.float32
        self._model = AutoModelForSeq2SeqLM.from_pretrained(self.model_dir, dtype=dtype).to(self._local_device).eval()

    def _translate_nllb(self, source: str, source_lang: str) -> str:
        self._tokenizer.src_lang = source_lang
        inputs = self._tokenizer(source, return_tensors="pt", truncation=True, max_length=512).to(self._local_device)
        with self._torch.inference_mode():
            output = self._model.generate(
                **inputs,
                forced_bos_token_id=self._tokenizer.convert_tokens_to_ids("zho_Hans"),
                max_new_tokens=512,
            )
        return self._tokenizer.batch_decode(output, skip_special_tokens=True)[0].strip()

    def _translate_translategemma(self, source: str, source_lang: str) -> str:
        messages = [{
            "role": "user",
            "content": [{
                "type": "text",
                "source_lang_code": source_lang,
                # The bundled TranslateGemma template registers ``zh`` (and
                # zh-Hans variants), but not the regional ``zh-CN`` spelling.
                "target_lang_code": "zh",
                "text": source,
            }],
        }]
        inputs = self._processor.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=True,
            return_dict=True,
            return_tensors="pt",
        )
        device = next(self._model.parameters()).device
        inputs = inputs.to(device)
        input_length = inputs["input_ids"].shape[-1]
        generation_kwargs = {
            "do_sample": False,
            "max_new_tokens": _translation_max_new_tokens(source),
            # Avoid the oversized/static cache path for short text fields.
            "cache_implementation": "dynamic",
        }
        with self._torch.inference_mode():
            try:
                output = self._model.generate(**inputs, **generation_kwargs)
            except (TypeError, ValueError):
                # Keep compatibility with Transformers versions that do not
                # expose cache_implementation on Gemma3 yet.
                generation_kwargs.pop("cache_implementation", None)
                output = self._model.generate(**inputs, **generation_kwargs)
        generated = output[0][input_length:]
        return self._processor.decode(generated, skip_special_tokens=True).strip()

    def _replace_names_with_placeholders(self, text: str) -> tuple[str, dict[str, str]]:
        names: dict[str, str] = {}
        for original, chinese in sorted(self.glossary.items(), key=lambda pair: len(pair[0]), reverse=True):
            if original not in text:
                # ASCII aliases are case-insensitive, but must be whole words:
                # e.g. the handle "akiyuzy" must not match a character alias.
                if not original.isascii() or not re.search(rf"(?<!\\w){re.escape(original)}(?!\\w)", text, flags=re.IGNORECASE):
                    continue
            # The trailing X prevents prefix collisions (N1 vs N10) during
            # restoration.  The old bare N0/N1 placeholders caused a later
            # name to be partially replaced, leaving wrong characters and
            # unexplained digits in the final message.
            placeholder = f"N{len(names)}X"
            if original.isascii():
                text = re.sub(rf"(?<!\\w){re.escape(original)}(?!\\w)", placeholder, text, flags=re.IGNORECASE)
            else:
                text = text.replace(original, placeholder)
            names[placeholder] = chinese
        return text, names

    def _restore_placeholders(self, text: str, names: dict[str, str]) -> str:
        result = str(text or "")
        for placeholder, chinese in names.items():
            result = re.sub(
                rf"{re.escape(placeholder[0])}\s*{re.escape(placeholder[1:-1])}\s*{re.escape(placeholder[-1])}",
                chinese,
                result,
                flags=re.IGNORECASE,
            )
            result = result.replace(placeholder, chinese)
        return result
