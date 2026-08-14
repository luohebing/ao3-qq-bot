from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (UniqueConstraint("qq_group_id", "name", name="uq_subscription_group_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    qq_group_id: Mapped[str] = mapped_column(String(32), index=True)
    ao3_tag_url: Mapped[str] = mapped_column(Text)
    ao3_feed_url: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16), default="both")
    new_check_interval: Mapped[int] = mapped_column(Integer, default=3600)
    updated_check_interval: Mapped[int] = mapped_column(Integer, default=3600)
    initialization_mode: Mapped[str] = mapped_column(String(16), default="silent")
    initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    message_mode: Mapped[str] = mapped_column(String(8), default="text")
    created_by: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_new_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_updated_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class GroupService(Base):
    """Per-group switch for scheduled subscription monitoring."""

    __tablename__ = "group_services"

    qq_group_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    pixiv_show_cover: Mapped[bool] = mapped_column(Boolean, default=False)
    erfen_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # ``text`` accepts text/face and animated-expression segments only;
    # ``all`` also captures ordinary images and other OneBot segment types.
    erfen_mode: Mapped[str] = mapped_column(String(16), default="text")
    ao3_translation_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    pixiv_translation_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # Kept for compatibility with the first shared-switch rollout.
    translation_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Work(Base):
    __tablename__ = "works"
    __table_args__ = (UniqueConstraint("subscription_id", "ao3_work_id", name="uq_work_subscription"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"), index=True)
    ao3_work_id: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(Text)
    authors: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at_ao3: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    chapters_current: Mapped[int] = mapped_column(Integer, default=0)
    chapters_total: Mapped[str] = mapped_column(String(24), default="?")
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    completion_status: Mapped[bool] = mapped_column(Boolean, default=False)
    metadata_json: Mapped[str] = mapped_column(Text, default="{}")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("subscription_id", "ao3_work_id", "event_key", name="uq_notification"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("subscriptions.id"), index=True)
    ao3_work_id: Mapped[str] = mapped_column(String(32), index=True)
    event_key: Mapped[str] = mapped_column(String(128))
    event_type: Mapped[str] = mapped_column(String(24))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ErrorLog(Base):
    __tablename__ = "error_logs"
    id: Mapped[int] = mapped_column(primary_key=True)
    component: Mapped[str] = mapped_column(String(64), index=True)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TranslationCache(Base):
    """Cross-group translation cache for one immutable work/source version."""

    __tablename__ = "translation_cache"
    __table_args__ = (
        UniqueConstraint("platform", "work_id", "source_hash", name="uq_translation_cache_version"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), index=True)
    work_id: Mapped[str] = mapped_column(String(64), index=True)
    source_hash: Mapped[str] = mapped_column(String(64), index=True)
    source_text: Mapped[str] = mapped_column(Text)
    translated_text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BotSetting(Base):
    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ErfenMessage(Base):
    __tablename__ = "erfen_messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    qq_group_id: Mapped[str] = mapped_column(String(32), index=True)
    content: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[str] = mapped_column(Text, default="")
    media_paths_json: Mapped[str] = mapped_column(Text, default="[]")
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PixivSubscription(Base):
    __tablename__ = "pixiv_subscriptions"
    __table_args__ = (UniqueConstraint("qq_group_id", "name", name="uq_pixiv_subscription_group_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    qq_group_id: Mapped[str] = mapped_column(String(32), index=True)
    tag: Mapped[str] = mapped_column(Text)
    initialized: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    message_mode: Mapped[str] = mapped_column(String(8), default="text")
    check_interval: Mapped[int] = mapped_column(Integer, default=3600)
    created_by: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PixivNovel(Base):
    __tablename__ = "pixiv_novels"
    __table_args__ = (UniqueConstraint("subscription_id", "pixiv_novel_id", name="uq_pixiv_novel_subscription"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    subscription_id: Mapped[int] = mapped_column(ForeignKey("pixiv_subscriptions.id"), index=True)
    pixiv_novel_id: Mapped[str] = mapped_column(String(32), index=True)
    title: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(Text)
    url: Mapped[str] = mapped_column(Text)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    word_count: Mapped[int] = mapped_column(Integer, default=0)
    tags_json: Mapped[str] = mapped_column(Text, default="[]")
    caption: Mapped[str] = mapped_column(Text, default="")
    cover_url: Mapped[str] = mapped_column(Text, default="")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PixivNotification(Base):
    __tablename__ = "pixiv_notifications"
    __table_args__ = (UniqueConstraint("qq_group_id", "pixiv_novel_id", name="uq_pixiv_notification_group_novel"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    qq_group_id: Mapped[str] = mapped_column(String(32), index=True)
    pixiv_novel_id: Mapped[str] = mapped_column(String(32), index=True)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
