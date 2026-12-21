"""Управление подключением к SQLite, транзакциями и бэкапами (Трек B1).

Единый экземпляр ``Database`` используется всеми репозиториями внутри одного
``StateManager``. Предоставляет:
- :meth:`connect` — открытие соединения с WAL, PRAGMA, ``row_factory``
- :meth:`transaction` — контекстный менеджер ``BEGIN IMMEDIATE``
- :meth:`savepoint` — вложенный сэйвпоинт для атомарного отката
- :meth:`backup_to` — бэкап через ``sqlite3.Connection.backup()``
- :meth:`init_schema` — применение схемы и миграций
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from typing_extensions import Self

from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.storage.db")


class Database:
    """Обёртка над ``sqlite3.Connection`` с безопасными настройками по умолчанию."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ connect
    def connect(self) -> sqlite3.Connection:
        """Открывает (или возвращает текущее) соединение с WAL и busy_timeout."""
        if self._conn is None:
            self._conn = sqlite3.connect(
                str(self.db_path), check_same_thread=False
            )
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 10000")
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ context
    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_obj: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    # ---------------------------------------------------------------- transaction
    def transaction(self) -> _TransactionContext:
        """Контекстный менеджер ``BEGIN IMMEDIATE`` для многшаговых изменений."""
        conn = self.connect()
        return _TransactionContext(conn)

    def savepoint(self, name: str) -> _SavepointContext:
        """Вложенный сэйвпоинт для атомарного отката части транзакции."""
        conn = self.connect()
        return _SavepointContext(conn, name)

    # ------------------------------------------------------------------ backup
    def backup_to(self, dest_path: Path) -> None:
        """Создаёт резервную копию БД через ``sqlite3.Connection.backup()``.

        Вызывается перед любой деструктивной миграцией схемы.
        """
        src = self.connect()
        dest = sqlite3.connect(str(dest_path))
        try:
            with dest:
                src.backup(dest)
        finally:
            dest.close()
        logger.info("Резервная копия БД создана: %s", dest_path)

    @property
    def conn(self) -> sqlite3.Connection:
        return self.connect()


class _TransactionContext:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self._conn.execute("BEGIN IMMEDIATE")
        return self._conn

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_obj: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self._conn.rollback()
        else:
            self._conn.commit()


class _SavepointContext:
    def __init__(self, conn: sqlite3.Connection, name: str) -> None:
        self._conn = conn
        self._name = name

    def __enter__(self) -> sqlite3.Connection:
        self._conn.execute(f"SAVEPOINT {self._name}")
        return self._conn

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_obj: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        if exc_type is not None:
            self._conn.execute(f"ROLLBACK TO SAVEPOINT {self._name}")
        else:
            self._conn.execute(f"RELEASE SAVEPOINT {self._name}")


def backup_before_migration(db_path: Path) -> None:
    """Автоматический бэкап `<db_path>.bak.<utc_ts>` перед деструктивной миграцией."""
    if not db_path.exists() or db_path.stat().st_size == 0:
        return
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    dest = db_path.with_suffix(f".bak.{ts}{db_path.suffix}")
    db = Database(db_path)
    db.backup_to(dest)
