from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .paths import default_data_dir, resolve_dir


class Settings(BaseSettings):
    # Keep comma-separated QQ ID fields as strings so placeholder values in
    # .env do not go through Pydantic's JSON decoder before our validator.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", enable_decoding=False
    )

    data_dir: str | None = Field(default=None, validation_alias="AO3_BOT_DATA_DIR")
    log_dir: str | None = Field(default=None, validation_alias="AO3_BOT_LOG_DIR")
    database_url: str | None = Field(default=None, validation_alias="AO3_BOT_DATABASE_URL")
    timezone: str = Field(default="Asia/Shanghai", validation_alias="AO3_BOT_TIMEZONE")
    proxy_url: str = Field(default="http://127.0.0.1:7890", validation_alias="AO3_PROXY_URL")
    mihomo_api_url: str = Field(default="http://127.0.0.1:9090", validation_alias="AO3_MIHOMO_API_URL")
    mihomo_api_secret: str | None = Field(default=None, validation_alias="AO3_MIHOMO_API_SECRET")
    mihomo_selector_group: str | None = Field(default=None, validation_alias="AO3_MIHOMO_SELECTOR_GROUP")
    mihomo_auto_group: str | None = Field(default=None, validation_alias="AO3_MIHOMO_AUTO_GROUP")
    admin_qq_ids: set[str] = Field(default_factory=set, validation_alias="AO3_ADMIN_QQ_IDS")
    default_group_ids: set[str] = Field(default_factory=set, validation_alias="AO3_DEFAULT_GROUP_IDS")
    max_message_length: int = Field(default=1800, validation_alias="AO3_MAX_MESSAGE_LENGTH")
    poll_tick_seconds: int = Field(default=30, validation_alias="AO3_POLL_TICK_SECONDS")
    pixiv_check_interval_seconds: int = Field(default=3600, validation_alias="PIXIV_CHECK_INTERVAL_SECONDS")
    pixiv_cover_cache_days: int = Field(default=7, validation_alias="PIXIV_COVER_CACHE_DAYS")
    # Translation is a process-wide backend. ``auto`` tries remote providers
    # in the configured order and falls back to the local model, then source
    # text. Group-level switches still only control whether a group receives
    # translations.
    translation_backend: str = Field(default="auto", validation_alias="AO3_TRANSLATION_BACKEND")
    translation_local_backend: str = Field(default="nllb", validation_alias="AO3_TRANSLATION_LOCAL_BACKEND")
    translation_deepl_api_key: str | None = Field(default=None, validation_alias="DEEPL_API_KEY")
    translation_azure_key: str | None = Field(default=None, validation_alias="AZURE_TRANSLATOR_KEY")
    translation_azure_region: str | None = Field(default=None, validation_alias="AZURE_TRANSLATOR_REGION")
    translation_azure_endpoint: str = Field(
        default="https://api.cognitive.microsofttranslator.com",
        validation_alias="AZURE_TRANSLATOR_ENDPOINT",
    )
    translation_api_timeout_seconds: float = Field(default=15.0, validation_alias="TRANSLATION_API_TIMEOUT_SECONDS")
    translation_idle_unload_seconds: int = Field(default=600, validation_alias="TRANSLATION_IDLE_UNLOAD_SECONDS")
    # TranslateGemma's Gemma3 architecture is currently unreliable through
    # bitsandbytes 4/8-bit loading; bf16 is the safe GPU/offload default.
    translation_quantization: str = Field(default="bf16", validation_alias="AO3_TRANSLATION_QUANTIZATION")
    # TorchAO's default group size 128 skips TranslateGemma projection layers
    # whose input width is 4304.  A smaller CUDA-compatible group size keeps
    # those layers quantized while remaining configurable for future builds.
    translation_torchao_group_size: int = Field(default=32, validation_alias="AO3_TRANSLATION_TORCHAO_GROUP_SIZE")
    translation_model_dir: str | None = Field(default=None, validation_alias="AO3_TRANSLATION_MODEL_DIR")
    # Optional Pixiv App-API credential.  The first token may be supplied in
    # .env; after a successful login the rotated token is persisted under the
    # project data directory so restarts do not require another browser login.
    pixiv_refresh_token: str | None = Field(default=None, validation_alias="PIXIV_REFRESH_TOKEN")

    @field_validator("admin_qq_ids", "default_group_ids", mode="before")
    @classmethod
    def comma_separated_set(cls, value: object) -> set[str]:
        if value is None or value == "":
            return set()
        if isinstance(value, str):
            return {item.strip() for item in value.split(",") if item.strip() and not item.startswith("<")}
        return {str(item) for item in value}  # type: ignore[union-attr]

    @property
    def resolved_data_dir(self) -> Path:
        return resolve_dir(self.data_dir, default_data_dir())

    @property
    def resolved_log_dir(self) -> Path:
        return resolve_dir(self.log_dir, self.resolved_data_dir / "logs")

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{(self.resolved_data_dir / 'ao3_qq_bot.db').as_posix()}"

    @property
    def resolved_pixiv_auth_file(self) -> Path:
        return self.resolved_data_dir / "pixiv_auth.json"

    @property
    def resolved_translation_model_dir(self) -> Path:
        backend = self.translation_backend.strip().lower()
        if backend in {"auto", "deepl", "azure", "deepl+azure", "azure+deepl"}:
            backend = self.translation_local_backend.strip().lower()
        default_name = "translategemma-4b-it" if backend in {"translategemma", "translate-gemma"} else "nllb-200-distilled-600M"
        return resolve_dir(self.translation_model_dir, self.resolved_data_dir / "models" / default_name)
