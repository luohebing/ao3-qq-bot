from __future__ import annotations

import json
import logging
import random
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable
from uuid import uuid4

from curl_cffi.requests import AsyncSession
from sqlalchemy import select

from .database import Database, utcnow
from .models import ErfenMessage, GroupService

Send = Callable[[str, object], Awaitable[None]]
SendCat = Callable[[str, Path], Awaitable[None]]
logger = logging.getLogger(__name__)


class ErfenService:
    sample_denominator = 36

    def __init__(self, db: Database, send: Send, send_cat: SendCat, cat_dir: Path, media_dir: Path) -> None:
        self.db, self.send = db, send
        self.send_cat, self.cat_dir, self.media_dir = send_cat, cat_dir, media_dir
        self._cat_last_sent: dict[str, float] = {}

    def enabled(self, group_id: str) -> bool:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            return bool(group and group.erfen_enabled)

    def mode(self, group_id: str) -> str:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            value = str(group.erfen_mode if group else "text").strip().lower()
            return value if value in {"text", "all"} else "text"

    def set_enabled(self, group_id: str, enabled: bool) -> None:
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            if group is None:
                session.add(GroupService(qq_group_id=group_id, enabled=False, erfen_enabled=enabled, updated_at=utcnow()))
            else:
                group.erfen_enabled, group.updated_at = enabled, utcnow()

    def set_mode(self, group_id: str, mode: str) -> None:
        mode = mode.strip().lower()
        if mode not in {"text", "all"}:
            raise ValueError("二分复读类型只能是 text 或 all")
        with self.db.session() as session:
            group = session.get(GroupService, group_id)
            if group is None:
                session.add(GroupService(qq_group_id=group_id, enabled=False, erfen_mode=mode, updated_at=utcnow()))
            else:
                group.erfen_mode, group.updated_at = mode, utcnow()

    @staticmethod
    def message_supported(message: Any, mode: str) -> bool:
        """Return whether a message matches the selected capture mode.

        The default mode deliberately excludes ordinary image segments and
        any other rich OneBot payload. NapCat marks animated QQ expressions
        as image segments with ``sub_type=1``; those are the only images
        accepted by the default mode. ``all`` keeps the previous full-payload
        behavior.
        """
        if mode == "all":
            return True
        segments = list(message)
        if not segments:
            return False
        has_content = False
        for segment in segments:
            kind = str(segment.type)
            data = dict(segment.data)
            if kind in {"text", "face"}:
                has_content = True
                continue
            if kind == "image" and str(data.get("sub_type", "0")) == "1":
                has_content = True
                continue
            return False
        return has_content

    async def maybe_record_message(self, group_id: str, message: Any) -> None:
        content = str(message)
        if not content or len(content) > 4000 or not self.enabled(group_id):
            return
        if not self.message_supported(message, self.mode(group_id)):
            return
        if random.randrange(self.sample_denominator) != 0:
            return
        captured = await self._capture_payload(message)
        if captured is None:
            return
        payload, media_paths = captured
        now = utcnow()
        with self.db.session() as session:
            session.add(ErfenMessage(
                qq_group_id=group_id,
                content=content,
                payload_json=json.dumps(payload, ensure_ascii=False, default=str),
                media_paths_json=json.dumps(media_paths, ensure_ascii=False),
                due_at=now + timedelta(seconds=random.randint(3 * 3600, 72 * 3600)),
                created_at=now,
            ))

    async def _capture_payload(self, message: Any) -> tuple[list[dict[str, Any]], list[str]] | None:
        payload: list[dict[str, Any]] = []
        media_paths: list[str] = []
        client = AsyncSession(impersonate="chrome", timeout=30)
        try:
            for segment in message:
                kind, data = str(segment.type), dict(segment.data)
                if kind == "image":
                    url = str(data.get("url") or "")
                    if not url:
                        self._delete_media(media_paths)
                        return None
                    suffix = Path(url.split("?", 1)[0]).suffix or ".jpg"
                    self.media_dir.mkdir(parents=True, exist_ok=True)
                    target = self.media_dir / f"{uuid4().hex}{suffix}"
                    response = await client.get(url)
                    if response.status_code != 200:
                        self._delete_media(media_paths)
                        return None
                    target.write_bytes(response.content)
                    media_paths.append(str(target))
                    payload.append({"type": "image", "path": str(target), "sub_type": str(data.get("sub_type", "0"))})
                else:
                    # Text, at/face, forwarded records, JSON cards and mini-program
                    # cards are retained as their original OneBot segment data.
                    payload.append({"type": kind, "data": data})
        except Exception:
            self._delete_media(media_paths)
            logger.warning("Failed to cache an Erfen media message", exc_info=True)
            return None
        finally:
            await client.close()
        return payload, media_paths

    async def maybe_send_cat(self, group_id: str, content: str) -> None:
        if "\u4e8c\u5206" not in content or not self.enabled(group_id):
            return
        now = time.monotonic()
        if now - self._cat_last_sent.get(group_id, 0) < 10:
            return
        cats = [path for path in self.cat_dir.glob("*") if path.is_file()] if self.cat_dir.exists() else []
        if not cats:
            return
        self._cat_last_sent[group_id] = now
        await self.send_cat(group_id, random.choice(cats))

    async def add_cat(self, message: Any) -> bool:
        """Store one replied image as a global 二分-keyword reaction asset."""
        segments = list(message)
        if len(segments) != 1 or str(segments[0].type) != "image":
            return False
        data = dict(segments[0].data)
        url = str(data.get("url") or "")
        local_file = Path(str(data.get("file") or ""))
        if not url and not local_file.is_file():
            return False
        client = AsyncSession(impersonate="chrome", timeout=30)
        try:
            if local_file.is_file():
                content = local_file.read_bytes()
            else:
                response = await client.get(url)
                if response.status_code != 200 or not response.content:
                    return False
                content = response.content
            suffix = Path(url.split("?", 1)[0]).suffix or local_file.suffix or ".jpg"
            self.cat_dir.mkdir(parents=True, exist_ok=True)
            (self.cat_dir / f"{uuid4().hex}{suffix}").write_bytes(content)
            return True
        except Exception:
            logger.warning("Failed to add an Erfen cat reaction", exc_info=True)
            return False
        finally:
            await client.close()

    async def run_due(self) -> None:
        now = utcnow()
        with self.db.session() as session:
            rows = list(session.scalars(select(ErfenMessage).where(ErfenMessage.sent_at.is_(None), ErfenMessage.due_at <= now).order_by(ErfenMessage.due_at).limit(3)))
        for row in rows:
            if not self.enabled(row.qq_group_id):
                continue
            try:
                await self.send(row.qq_group_id, self.payload_for(row))
            except Exception:
                logger.warning("Erfen replay failed; dropping expired payload %s", row.id, exc_info=True)
            finally:
                self._finish(row.id)

    def payload_for(self, row: ErfenMessage) -> object:
        if row.payload_json:
            try:
                return json.loads(row.payload_json)
            except json.JSONDecodeError:
                pass
        return row.content

    def _finish(self, row_id: int) -> None:
        with self.db.session() as session:
            row = session.get(ErfenMessage, row_id)
            if row and row.sent_at is None:
                self._delete_media(self._media_paths(row))
                row.sent_at = utcnow()

    @staticmethod
    def _media_paths(row: ErfenMessage) -> list[str]:
        try:
            return [str(value) for value in json.loads(row.media_paths_json)]
        except json.JSONDecodeError:
            return []

    @staticmethod
    def _delete_media(paths: list[str]) -> None:
        for raw_path in paths:
            Path(raw_path).unlink(missing_ok=True)

    def sample_for_test(self, group_id: str) -> ErfenMessage | None:
        with self.db.session() as session:
            # Test previews must not resurrect a message that the scheduled
            # replayer has already sent.  Keep only pending samples here;
            # ``/erfen test`` still deliberately does not consume the row.
            rows = list(session.scalars(
                select(ErfenMessage)
                .where(
                    ErfenMessage.qq_group_id == group_id,
                    ErfenMessage.sent_at.is_(None),
                )
                .limit(100)
            ))
        usable = [row for row in rows if row.payload_json or "[image:" not in row.content]
        return random.choice(usable) if usable else None
