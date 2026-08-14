from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Iterator

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import Base, ErrorLog


def utcnow() -> datetime:
    return datetime.now(UTC)


class Database:
    def __init__(self, url: str) -> None:
        connect_args = {"check_same_thread": False, "timeout": 30} if url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(url, connect_args=connect_args)
        if url.startswith("sqlite"):
            event.listen(self.engine, "connect", self._configure_sqlite)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)

    @staticmethod
    def _configure_sqlite(dbapi_connection: object, _: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[union-attr]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    def create_schema(self) -> None:
        Base.metadata.create_all(self.engine)
        if self.engine.url.get_backend_name() == "sqlite":
            # Lightweight migrations for databases created before per-subscription
            # check intervals were introduced.
            with self.engine.begin() as connection:
                columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(pixiv_subscriptions)")}
                if columns and "check_interval" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE pixiv_subscriptions ADD COLUMN check_interval INTEGER NOT NULL DEFAULT 3600"
                    )
                if columns and "message_mode" not in columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE pixiv_subscriptions ADD COLUMN message_mode VARCHAR(8) NOT NULL DEFAULT 'text'"
                    )
                ao3_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(subscriptions)")}
                if ao3_columns and "message_mode" not in ao3_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE subscriptions ADD COLUMN message_mode VARCHAR(8) NOT NULL DEFAULT 'text'"
                    )
                group_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(group_services)")}
                if group_columns and "pixiv_show_cover" not in group_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE group_services ADD COLUMN pixiv_show_cover BOOLEAN NOT NULL DEFAULT 0"
                    )
                if group_columns and "erfen_enabled" not in group_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE group_services ADD COLUMN erfen_enabled BOOLEAN NOT NULL DEFAULT 0"
                    )
                if group_columns and "erfen_mode" not in group_columns:
                    connection.exec_driver_sql(
                        "ALTER TABLE group_services ADD COLUMN erfen_mode VARCHAR(16) NOT NULL DEFAULT 'text'"
                    )
                if group_columns and "translation_enabled" not in group_columns:
                    connection.exec_driver_sql("ALTER TABLE group_services ADD COLUMN translation_enabled BOOLEAN NOT NULL DEFAULT 0")
                split_translation_added = False
                if group_columns and "ao3_translation_enabled" not in group_columns:
                    connection.exec_driver_sql("ALTER TABLE group_services ADD COLUMN ao3_translation_enabled BOOLEAN NOT NULL DEFAULT 0")
                    split_translation_added = True
                if group_columns and "pixiv_translation_enabled" not in group_columns:
                    connection.exec_driver_sql("ALTER TABLE group_services ADD COLUMN pixiv_translation_enabled BOOLEAN NOT NULL DEFAULT 0")
                    split_translation_added = True
                if split_translation_added and "translation_enabled" in group_columns:
                    # Preserve a previously selected shared setting exactly once.
                    connection.exec_driver_sql(
                        "UPDATE group_services SET ao3_translation_enabled = translation_enabled, "
                        "pixiv_translation_enabled = translation_enabled"
                    )
                erfen_columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(erfen_messages)")}
                if erfen_columns and "payload_json" not in erfen_columns:
                    connection.exec_driver_sql("ALTER TABLE erfen_messages ADD COLUMN payload_json TEXT NOT NULL DEFAULT ''")
                if erfen_columns and "media_paths_json" not in erfen_columns:
                    connection.exec_driver_sql("ALTER TABLE erfen_messages ADD COLUMN media_paths_json TEXT NOT NULL DEFAULT '[]'")
                connection.exec_driver_sql(
                    "UPDATE subscriptions SET new_check_interval = 3600, updated_check_interval = 3600 "
                    "WHERE new_check_interval = 300 AND updated_check_interval = 900"
                )

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self.sessions()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def backup(self, destination: Path) -> None:
        """Use SQLite's backup API; safe while the bot is writing."""
        if self.engine.url.get_backend_name() != "sqlite":
            raise ValueError("backup is only implemented for SQLite")
        import sqlite3

        destination.parent.mkdir(parents=True, exist_ok=True)
        source_path = self.engine.url.database
        if not source_path:
            raise ValueError("SQLite database path is unavailable")
        with sqlite3.connect(source_path) as source, sqlite3.connect(destination) as target:
            source.backup(target)

    def record_error(self, component: str, message: str) -> None:
        with self.session() as session:
            session.add(ErrorLog(component=component, message=message[:4000], created_at=utcnow()))
