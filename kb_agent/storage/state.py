"""Управление состоянием приложения в SQLite (Этап 1).

Каноническое изменяемое хранилище — один SQLite-файл; также меняются файлы vault и sources.yaml.
Таблицы: raw_queue, notes (канонические метаданные заметок), notes_fts (FTS5-проекция),
note_links, feedback, prompt_history, processed, pending_changes (Этап 4), sources (Этап 4).
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import TracebackType
from typing import ClassVar, cast

from typing_extensions import Self

from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.storage.state")

# Токен для FTS5: буквы/цифры, допускается дефис внутри слова.
# За счёт этого кавычки, звёздочки и прочие операторы FTS5 в запрос не попадают.
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


def _migrate_feedback_allow_zero(conn: sqlite3.Connection) -> None:
    """Разрешает score = 0 (сообщения обратной связи без оценки).

    Миграция идемпотентна: если таблица уже допускает 0, ничего не делает.
    Выполняется в одной транзакции (BEGIN IMMEDIATE ... COMMIT), поэтому
    падение не оставляет БД в полумигрированном состоянии. Остатки
    feedback_v2 от предыдущего неудачного запуска удаляются перед началом.
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'feedback'"
    ).fetchone()
    if row and "BETWEEN 0 AND 5" in (row["sql"] or ""):
        return

    conn.execute("BEGIN IMMEDIATE")
    try:
        # Удаляем остатки feedback_v2 от предыдущего неудачного запуска,
        # чтобы начать миграцию с чистого листа.
        conn.execute("DROP TABLE IF EXISTS feedback_v2")

        conn.execute(
            """
            CREATE TABLE feedback_v2 (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                note_id TEXT NOT NULL,
                score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 5),
                comment TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        has_old_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'feedback'"
        ).fetchone()
        if has_old_table:
            conn.execute(
                """
                INSERT OR IGNORE INTO feedback_v2 (id, note_id, score, comment, created_at)
                SELECT id, note_id, score, comment, created_at FROM feedback
                """
            )
            conn.execute("DROP TABLE feedback")
        conn.execute("ALTER TABLE feedback_v2 RENAME TO feedback")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    logger.info("Миграция feedback: разрешён score = 0")


SchemaStep = str | Callable[[sqlite3.Connection], None]

_SCHEMA = [
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS raw_queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT NOT NULL,
            external_id TEXT NOT NULL,
            canonical_url TEXT,
            title TEXT,
            raw_text TEXT,
            raw_hash TEXT UNIQUE,
            received_at TEXT NOT NULL DEFAULT (datetime('now')),
            state TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','processing','processed','skipped','failed')),
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT,
            next_retry_at TEXT,
            skipped_reason TEXT,
            UNIQUE(source_id, external_id)
        );
        """,
    ),
    (
        2,
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(
            note_id UNINDEXED,
            title,
            tags,
            topic,
            content
        );
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS note_links (
            source_note_id TEXT NOT NULL,
            target_note_id TEXT NOT NULL,
            link_type TEXT NOT NULL CHECK (link_type IN ('references','contradicts','updates','extends')),
            PRIMARY KEY (source_note_id, target_note_id, link_type)
        );
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id TEXT NOT NULL,
            score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 5),
            comment TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        5,
        """
        CREATE TABLE IF NOT EXISTS prompt_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            prompt_name TEXT NOT NULL,
            version INTEGER NOT NULL,
            content TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            approved_by TEXT,
            reverted_from INTEGER
        );
        """,
    ),
    (
        6,
        """
        CREATE TABLE IF NOT EXISTS processed (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            key TEXT UNIQUE NOT NULL,
            processed_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        7,
        """
        ALTER TABLE raw_queue ADD COLUMN published_at TEXT;
        """,
    ),
    (
        8,
        """
        CREATE TABLE IF NOT EXISTS pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT
        );
        """,
    ),
    (
        9,
        """
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT UNIQUE NOT NULL,
            source_type TEXT NOT NULL CHECK (source_type IN ('telegram','youtube')),
            channel TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        10,
        _migrate_feedback_allow_zero,
    ),
    (
        11,
        """
        ALTER TABLE raw_queue ADD COLUMN processing_started_at TEXT;
        ALTER TABLE raw_queue ADD COLUMN lease_expires_at TEXT;
        """,
    ),
    (
        12,
        """
        CREATE TABLE IF NOT EXISTS notes (
            note_id TEXT PRIMARY KEY,
            title TEXT,
            topic TEXT,
            tags TEXT,
            source_id TEXT,
            external_id TEXT,
            canonical_url TEXT,
            file_path TEXT,
            content_hash TEXT,
            revision INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        13,
        """
        -- Пересоздаём pending_changes: добавляем колонки ревизии/TTL/отказа/аудита
        -- и расширяем CHECK-констрейнт статуса (значение 'expired' не входит в
        -- старую проверку, поэтому простого ALTER TABLE ADD COLUMN недостаточно).
        DROP TABLE IF EXISTS pending_changes_old;
        ALTER TABLE pending_changes RENAME TO pending_changes_old;
        CREATE TABLE pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT,
            revision INTEGER DEFAULT 0,
            expires_at TEXT,
            reject_reason TEXT,
            content_hash TEXT
        );
        INSERT INTO pending_changes (id, change_id, action, entity_type, entity_id, parameters, status,
                                     created_at, confirmed_at, applied_at, confirmed_by, result)
        SELECT id, change_id, action, entity_type, entity_id, parameters, status,
               created_at, confirmed_at, applied_at, confirmed_by, result
        FROM pending_changes_old;
        DROP TABLE pending_changes_old;
        """,
    ),
    (
        14,
        """
        CREATE TABLE IF NOT EXISTS prompt_proposals (
            proposal_id TEXT PRIMARY KEY,
            target TEXT NOT NULL CHECK (target IN ('prompt','config','source')),
            target_name TEXT NOT NULL,
            current_version INTEGER,
            proposed_version INTEGER,
            diff TEXT,
            reason TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'proposed'
                CHECK (status IN ('proposed','confirmed','applied','rejected','failed')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            test_passed INTEGER NOT NULL DEFAULT 0,
            eval_set_id TEXT
        );
        """,
    ),
    (
        15,
        """
        ALTER TABLE pending_changes ADD COLUMN diff TEXT;
        """,
    ),
    (
        16,
        """
        ALTER TABLE pending_changes ADD COLUMN created_by TEXT;
        """,
    ),
    (
        17,
        """
        ALTER TABLE notes ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        18,
        """
        ALTER TABLE sources ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        19,
        """
        CREATE TABLE IF NOT EXISTS note_raw_content (
            note_id TEXT PRIMARY KEY,
            raw_content TEXT NOT NULL,
            source_id TEXT,
            external_id TEXT,
            canonical_url TEXT,
            raw_hash TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        20,
        """
        ALTER TABLE notes ADD COLUMN is_archived INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        21,
        """
        ALTER TABLE prompt_history ADD COLUMN prompt_type TEXT NOT NULL DEFAULT 'search';
        """,
    ),
    (
        22,
        """
        CREATE TABLE IF NOT EXISTS generation_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            note_id TEXT,
            operation TEXT NOT NULL CHECK (operation IN ('summarize','answer','insights')),
            model TEXT NOT NULL,
            prompt_name TEXT,
            prompt_version INTEGER,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            latency_ms REAL NOT NULL DEFAULT 0,
            cost_usd REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        23,
        """
        ALTER TABLE raw_queue ADD COLUMN note_id TEXT;
        """,
    ),
    (
        24,
        """
        ALTER TABLE notes ADD COLUMN content TEXT;
        """,
    ),
    (
        25,
        """
        CREATE TABLE IF NOT EXISTS agent_memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            memory_id TEXT UNIQUE NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            importance INTEGER NOT NULL DEFAULT 3 CHECK (importance BETWEEN 1 AND 5),
            session_id TEXT,
            source TEXT NOT NULL DEFAULT 'agent',
            ttl_days INTEGER,
            expires_at TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
            memory_id UNINDEXED,
            content,
            tags
        );
        """,
    ),
    (
        26,
        """
        CREATE TABLE IF NOT EXISTS note_embeddings (
            note_id TEXT PRIMARY KEY,
            embedding TEXT NOT NULL,
            model TEXT NOT NULL,
            dimension INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (note_id) REFERENCES notes(note_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_note_embeddings_model ON note_embeddings(model);
        """,
    ),
    (
        27,
        """
        DROP TABLE IF EXISTS sources_old;
        ALTER TABLE sources RENAME TO sources_old;
        CREATE TABLE sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id TEXT UNIQUE NOT NULL,
            source_type TEXT NOT NULL,
            channel TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            is_private INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO sources (id, source_id, source_type, channel, enabled, added_at, updated_at, is_private)
        SELECT id, source_id, source_type, channel, enabled, added_at, updated_at, is_private
        FROM sources_old;
        DROP TABLE sources_old;
        """,
    ),
    (
        28,
        """
        CREATE TABLE IF NOT EXISTS entities (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            type TEXT,
            canonical_name TEXT NOT NULL,
            UNIQUE(name, type)
        );
        CREATE TABLE IF NOT EXISTS note_entities (
            note_id TEXT NOT NULL,
            entity_id INTEGER NOT NULL REFERENCES entities(id) ON DELETE CASCADE,
            PRIMARY KEY (note_id, entity_id)
        );
        CREATE INDEX IF NOT EXISTS idx_note_entities_entity ON note_entities(entity_id);
        ALTER TABLE notes ADD COLUMN key_claims TEXT;
        ALTER TABLE notes ADD COLUMN confidence REAL;
        """,
    ),
    (
        29,
        """
        CREATE TABLE IF NOT EXISTS digests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL,
            period_start TEXT,
            period_end TEXT,
            file_path TEXT,
            content_hash TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """,
    ),
    (
        30,
        """
        CREATE TABLE IF NOT EXISTS agent_sessions (
            session_id TEXT PRIMARY KEY,
            started_at TEXT NOT NULL DEFAULT (datetime('now')),
            last_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
            message_count INTEGER NOT NULL DEFAULT 0,
            summary TEXT
        );
        """,
    ),
    (
        31,
        """
        DROP TABLE IF EXISTS pending_changes_old;
        ALTER TABLE pending_changes RENAME TO pending_changes_old;
        CREATE TABLE pending_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            change_id TEXT UNIQUE NOT NULL,
            action TEXT NOT NULL CHECK (action IN ('add_source','remove_source','enable_source','update_profile','revert_prompt','reject_proposal','merge_notes')),
            entity_type TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending','confirmed','applied','rejected','failed','expired')),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            confirmed_at TEXT,
            applied_at TEXT,
            confirmed_by TEXT,
            result TEXT,
            revision INTEGER DEFAULT 0,
            expires_at TEXT,
            reject_reason TEXT,
            content_hash TEXT,
            diff TEXT,
            created_by TEXT
        );
        INSERT INTO pending_changes (id, change_id, action, entity_type, entity_id, parameters, status,
                                     created_at, confirmed_at, applied_at, confirmed_by, result,
                                     revision, expires_at, reject_reason, content_hash, diff, created_by)
        SELECT id, change_id, action, entity_type, entity_id, parameters, status,
               created_at, confirmed_at, applied_at, confirmed_by, result,
               revision, expires_at, reject_reason, content_hash, diff, created_by
        FROM pending_changes_old;
        DROP TABLE pending_changes_old;
        """,
    ),
    (
        32,
        """
        ALTER TABLE agent_sessions ADD COLUMN summarized_count INTEGER NOT NULL DEFAULT 0;
        """,
    ),
    (
        33,
        """
        CREATE INDEX IF NOT EXISTS idx_raw_queue_state_retry
            ON raw_queue(state, next_retry_at, lease_expires_at);
        CREATE INDEX IF NOT EXISTS idx_notes_source_external
            ON notes(source_id, external_id);
        CREATE INDEX IF NOT EXISTS idx_notes_topic_flags
            ON notes(topic, is_archived, is_private);
        CREATE INDEX IF NOT EXISTS idx_note_links_target
            ON note_links(target_note_id);
        CREATE INDEX IF NOT EXISTS idx_feedback_note
            ON feedback(note_id);
        CREATE INDEX IF NOT EXISTS idx_pending_changes_status_expires
            ON pending_changes(status, expires_at);
        CREATE INDEX IF NOT EXISTS idx_prompt_history_name_active
            ON prompt_history(prompt_name, is_active);
        """,
    ),
]

SCHEMA_VERSION = max(v for v, _ in _SCHEMA)


class StateManager:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: sqlite3.Connection | None = None

    def connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.execute("PRAGMA journal_mode = WAL")
            self._conn.execute("PRAGMA busy_timeout = 10000")
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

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

    def init_db(self) -> int:
        conn = self.connect()
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY
            );
            """
        )
        conn.commit()
        row = conn.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        ).fetchone()
        current_version = row["version"] if row else 0
        for version, step in _SCHEMA:
            if version > current_version:
                # Шаг может быть SQL-скриптом или функцией-миграцией (для шагов,
                # которым нужны проверки/транзакции).
                if callable(step):
                    step(conn)
                elif isinstance(step, str):
                    conn.executescript(step)
                conn.execute(
                    "INSERT OR REPLACE INTO schema_version (version) VALUES (?)",
                    (version,),
                )
                conn.commit()
                current_version = version
        return current_version

    def enqueue(
        self,
        source_id: str,
        external_id: str,
        canonical_url: str,
        title: str,
        raw_text: str,
        raw_hash: str,
        published_at: str | None = None,
    ) -> int | None:
        """Добавляет элемент в очередь. Возвращает ID новой записи или None, если уже существует."""
        conn = self.connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO raw_queue (source_id, external_id, canonical_url, title, raw_text, raw_hash, published_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (source_id, external_id, canonical_url, title, raw_text, raw_hash, published_at),
            )
            conn.commit()
            return cur.lastrowid
        except sqlite3.IntegrityError:
            # Запись уже существует (по external_id или raw_hash)
            conn.rollback()
            return None

    def get_queue_item(self, queue_id: int) -> dict | None:
        """Возвращает запись raw_queue по id."""
        conn = self.connect()
        row = conn.execute("SELECT * FROM raw_queue WHERE id = ?", (queue_id,)).fetchone()
        return dict(row) if row else None

    def get_queue_item_by_external(self, source_id: str, external_id: str) -> dict | None:
        """Возвращает запись raw_queue по паре (source_id, external_id)."""
        conn = self.connect()
        row = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE source_id = ? AND external_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (source_id, external_id),
        ).fetchone()
        return dict(row) if row else None

    def update_queue_item_content(
        self,
        source_id: str,
        external_id: str,
        *,
        title: str,
        raw_text: str,
        raw_hash: str,
        published_at: str | None = None,
    ) -> bool:
        """Обновляет содержимое существующего элемента очереди и возвращает в 'new'.

        Нужно локальным файлам: изменившийся файл того же пути должен
        переимпортироваться, а не теряться из-за UNIQUE(source_id, external_id).
        """
        conn = self.connect()
        cur = conn.execute(
            """
            UPDATE raw_queue
            SET title = ?, raw_text = ?, raw_hash = ?, published_at = ?,
                state = 'new', attempts = 0, last_error = NULL,
                next_retry_at = NULL, skipped_reason = NULL, note_id = NULL
            WHERE source_id = ? AND external_id = ?
            """,
            (title, raw_text, raw_hash, published_at, source_id, external_id),
        )
        conn.commit()
        return cur.rowcount > 0

    def set_queue_item_note_id(self, queue_id: int, note_id: str) -> None:
        """Сохраняет note_id в записи raw_queue (для идемпотентного повтора).

        Вызывается сразу после успешной записи файла в vault, чтобы при
        повторной обработке того же элемента использовать тот же note_id и не
        создавать дубли файлов.
        """
        conn = self.connect()
        conn.execute(
            "UPDATE raw_queue SET note_id = ? WHERE id = ?",
            (note_id, queue_id),
        )
        conn.commit()

    def get_queue_items_without_note_id(self) -> list[dict]:
        """Возвращает элементы raw_queue в состоянии processed/failed, у которых
        не сохранён note_id (возможны потерянные записи после частичного сбоя)."""
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE state IN ('processed', 'failed')
              AND note_id IS NULL
            ORDER BY received_at DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def get_next_new(self) -> dict | None:
        conn = self.connect()
        row = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE state = 'new'
            ORDER BY received_at ASC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None

    def mark_processing(self, queue_id: int) -> None:
        """Переводит элемент очереди в состояние 'processing'.

        Счётчик ``attempts`` здесь не увеличивается: его ведёт ``claim_next``
        (единственное место инкремента), чтобы одна попытка не учитывалась дважды.
        """
        conn = self.connect()
        conn.execute(
            "UPDATE raw_queue SET state = 'processing' WHERE id = ?",
            (queue_id,),
        )
        conn.commit()

    def mark_processed(self, queue_id: int) -> None:
        conn = self.connect()
        conn.execute("UPDATE raw_queue SET state = 'processed' WHERE id = ?", (queue_id,))
        conn.commit()

    def mark_skipped(self, queue_id: int, reason: str) -> None:
        conn = self.connect()
        conn.execute(
            "UPDATE raw_queue SET state = 'skipped', skipped_reason = ? WHERE id = ?",
            (reason, queue_id),
        )
        conn.commit()

    def mark_failed(
        self,
        queue_id: int,
        error: str,
        next_retry_at: str | None = None,
        *,
        backoff: bool = True,
    ) -> None:
        """Помечает элемент очереди как ``failed`` с планом повторного запуска.

        Если ``next_retry_at`` не задан и ``backoff=True``, вычисляется время
        следующей попытки с экспоненциальной задержкой на основе текущего
        ``attempts``: ``min(2^(attempts-1) минут, 24 часа)`` — то есть
        1, 2, 4, 8, … минут после первой, второй, третьей неудачи.
        Это позволяет ``claim_next`` автоматически подхватить элемент после
        истечения задержки (P1-06: failed-элементы не застревают навсегда).

        Счётчик ``attempts`` здесь НЕ увеличивается: его ведёт ``claim_next``
        (единственное место инкремента). Раньше он увеличивался в обоих местах,
        из-за чего backoff рос вдвое быстрее задуманного.
        """
        conn = self.connect()
        if next_retry_at is None and backoff:
            row = conn.execute(
                "SELECT attempts FROM raw_queue WHERE id = ?", (queue_id,)
            ).fetchone()
            current_attempts = int(row["attempts"] or 0) if row else 0
            # Экспоненциальный backoff: 1, 2, 4, 8, ... минут, максимум 24 часа.
            delay_minutes = min(2 ** max(0, current_attempts - 1), 60 * 24)
            next_retry_at = (
                datetime.now(timezone.utc) + timedelta(minutes=delay_minutes)
            ).isoformat()
        conn.execute(
            """
            UPDATE raw_queue
            SET state = 'failed', last_error = ?, next_retry_at = ?,
                lease_expires_at = NULL
            WHERE id = ?
            """,
            (error, next_retry_at, queue_id),
        )
        conn.commit()

    def claim_next(
        self,
        lease_seconds: int = 300,
    ) -> dict | None:
        """Автоматически захватывает задание для обработки.

        Выбирает элемент в состоянии 'new', либо 'processing'/'failed'
        с истекшим lease (lease_expires_at < now) либо failed с
        next_retry_at <= now. Возвращает запись или None.

        Счётчик ``attempts`` увеличивается именно здесь — это единственное
        место инкремента (иначе backoff рос бы вдвое быстрее задуманного).

        Использует BEGIN IMMEDIATE для защиты от параллельных воркеров.
        """
        conn = self.connect()
        now = datetime.now(timezone.utc).isoformat()

        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                """
                SELECT * FROM raw_queue
                WHERE (
                    state = 'new'
                    OR (state = 'processing' AND lease_expires_at IS NOT NULL AND lease_expires_at < ?)
                    OR (state = 'failed' AND next_retry_at IS NOT NULL AND next_retry_at <= ?)
                )
                ORDER BY received_at ASC
                LIMIT 1
                """,
                (now, now),
            ).fetchone()

            if row is None:
                conn.rollback()
                return None

            queue_id = row["id"]
            lease_expires = (
                datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
            ).isoformat()

            conn.execute(
                """
                UPDATE raw_queue
                SET state = 'processing',
                    attempts = attempts + 1,
                    processing_started_at = ?,
                    lease_expires_at = ?
                WHERE id = ?
                """,
                (now, lease_expires, queue_id),
            )
            conn.commit()
            claimed = dict(row)
            claimed["state"] = "processing"
            claimed["attempts"] = int(claimed.get("attempts") or 0) + 1
            claimed["processing_started_at"] = now
            claimed["lease_expires_at"] = lease_expires
            return claimed
        except Exception:
            conn.rollback()
            raise

    def release_lease(self, queue_id: int) -> None:
        """Освобождает lease, возвращая элемент в состояние 'new' (если не был завершён)."""
        conn = self.connect()
        conn.execute(
            """
            UPDATE raw_queue
            SET state = 'new',
                processing_started_at = NULL,
                lease_expires_at = NULL
            WHERE id = ? AND state = 'processing'
            """,
            (queue_id,),
        )
        conn.commit()

    def index_note(
        self,
        note_id: str,
        title: str,
        tags: str,
        topic: str,
        content: str,
        *,
        source_id: str | None = None,
        external_id: str | None = None,
        canonical_url: str | None = None,
        file_path: str | None = None,
        content_hash: str | None = None,
        revision: int = 1,
        is_private: int = 0,
        is_archived: int = 0,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Индексирует заметку в обе таблицы (notes + notes_fts) в одной транзакции.

        ``notes`` — каноническое хранилище метаданных, ``notes_fts`` — rebuildable
        проекция для полнотекстового поиска. При повторной индексации того же
        note_id запись в notes обновляется (revision увеличивается).
        """
        c = conn or self.connect()
        own = conn is None
        try:
            if own:
                c.execute("BEGIN IMMEDIATE")
            # Проверяем существующую запись: если content_hash не изменился,
            # не перезаписываем и не увеличиваем revision (идемпотентность).
            existing = c.execute(
                "SELECT content_hash, revision FROM notes WHERE note_id = ?",
                (note_id,),
            ).fetchone()
            if (
                existing is not None
                and existing["content_hash"] is not None
                and existing["content_hash"] == content_hash
            ):
                # Содержимое не изменилось — обновляем только FTS-проекцию,
                # revision оставляем без изменений.
                c.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
                c.execute(
                    """
                    INSERT INTO notes_fts (note_id, title, tags, topic, content)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (note_id, title, tags, topic, content),
                )
                if own:
                    c.commit()
                return
            c.execute(
                """
                INSERT INTO notes (note_id, title, tags, topic, source_id, external_id, canonical_url,
                                   file_path, content_hash, content, revision, is_private, is_archived,
                                   created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                ON CONFLICT(note_id) DO UPDATE SET
                    title = excluded.title,
                    tags = excluded.tags,
                    topic = excluded.topic,
                    source_id = excluded.source_id,
                    external_id = excluded.external_id,
                    canonical_url = excluded.canonical_url,
                    file_path = excluded.file_path,
                    content_hash = excluded.content_hash,
                    content = excluded.content,
                    revision = notes.revision + 1,
                    is_private = excluded.is_private,
                    is_archived = excluded.is_archived,
                    updated_at = datetime('now')
                """,
                (
                    note_id,
                    title,
                    tags,
                    topic,
                    source_id,
                    external_id,
                    canonical_url,
                    file_path,
                    content_hash,
                    content,
                    revision,
                    is_private,
                    is_archived,
                ),
            )
            c.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
            c.execute(
                """
                INSERT INTO notes_fts (note_id, title, tags, topic, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (note_id, title, tags, topic, content),
            )
            if own:
                c.commit()
        except Exception:
            if own:
                c.rollback()
            raise

    def remove_from_index(self, note_id: str) -> None:
        """Удаляет заметку из FTS-проекции (запись в notes сохраняется)."""
        conn = self.connect()
        conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
        conn.commit()

    def save_raw_content(
        self,
        note_id: str,
        raw_content: str,
        *,
        source_id: str | None = None,
        external_id: str | None = None,
        canonical_url: str | None = None,
        raw_hash: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Сохраняет/обновляет исходное содержимое заметки, привязанное к note_id.

        Хранится отдельно от суммаризации, чтобы заметку можно было
        пересобрать другой моделью или промптом без повторного сбора источника.
        """
        c = conn or self.connect()
        own = conn is None
        try:
            if own:
                c.execute("BEGIN IMMEDIATE")
            c.execute(
                """
                INSERT INTO note_raw_content (note_id, raw_content, source_id, external_id,
                                              canonical_url, raw_hash, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
                ON CONFLICT(note_id) DO UPDATE SET
                    raw_content = excluded.raw_content,
                    source_id = excluded.source_id,
                    external_id = excluded.external_id,
                    canonical_url = excluded.canonical_url,
                    raw_hash = excluded.raw_hash,
                    updated_at = datetime('now')
                """,
                (note_id, raw_content, source_id, external_id, canonical_url, raw_hash),
            )
            if own:
                c.commit()
        except Exception:
            if own:
                c.rollback()
            raise

    def get_raw_content(self, note_id: str) -> dict | None:
        """Возвращает исходное содержимое заметки по note_id или None."""
        conn = self.connect()
        row = conn.execute(
            "SELECT * FROM note_raw_content WHERE note_id = ?", (note_id,)
        ).fetchone()
        return dict(row) if row else None

    def get_note_by_external(self, source_id: str, external_id: str) -> dict | None:
        """Находит существующую заметку по паре (source_id, external_id).

        Используется для идемпотентного обновления: при повторном сборе
        того же источника обновляем уже имеющуюся заметку (revision + 1),
        а не создаём новую.
        """
        conn = self.connect()
        row = conn.execute(
            """
            SELECT * FROM notes
            WHERE source_id = ? AND external_id = ?
            ORDER BY revision DESC
            LIMIT 1
            """,
            (source_id, external_id),
        ).fetchone()
        return dict(row) if row else None

    def list_queue(self, state: str | None = None, limit: int = 100) -> list[dict]:
        """Возвращает элементы raw_queue, опционально отфильтрованные по состоянию.

        Например, state='skipped' — просмотр пропущенных материалов, которые
        можно вернуть в ``new`` через ``kb-agent retry <id>``.
        """
        conn = self.connect()
        if state:
            rows = conn.execute(
                """
                SELECT * FROM raw_queue
                WHERE state = ?
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (state, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM raw_queue
                ORDER BY received_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def set_note_archived(self, note_id: str, archived: bool = True) -> bool:
        """Устанавливает/снимает флаг is_archived у заметки.

        Архивные заметки исключаются из обычного поиска (state.search с
        include_archived=False) и из каталога, но остаются в notes и FTS
        для возможности восстановления.
        """
        conn = self.connect()
        cur = conn.execute(
            "UPDATE notes SET is_archived = ?, updated_at = datetime('now') WHERE note_id = ?",
            (1 if archived else 0, note_id),
        )
        conn.commit()
        return cur.rowcount > 0

    def merge_notes(
        self,
        keep_note_id: str,
        drop_note_id: str,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        """Объединяет две заметки: ``drop_note_id`` архивируется, а ``keep_note_id`` остаётся.

        Выполняется в одной транзакции ``BEGIN IMMEDIATE`` (защита от параллельного
        запуска). Никакая заметка не удаляется физически из ``notes`` — дубль только
        помечается ``is_archived = 1``, чтобы сохранить историю и возможность отката.

        Переносит все ссылки из ``note_links``, указывавшие на дубль, на основную
        заметку (самоссылки и дубликаты удаляются). При необходимости копирует
        ``raw_content`` дубля в основную заметку и удаляет дубль из ``notes_fts``.

        Возвращает отчёт с ключами:
        kept_note_id, dropped_note_id, links_moved, raw_content_moved, fts_entries_removed.
        """
        own_transaction = conn is None
        conn = conn or self.connect()
        if own_transaction:
            conn.execute("BEGIN IMMEDIATE")
        try:
            keep_row = conn.execute(
                "SELECT * FROM notes WHERE note_id = ?", (keep_note_id,)
            ).fetchone()
            drop_row = conn.execute(
                "SELECT * FROM notes WHERE note_id = ?", (drop_note_id,)
            ).fetchone()
            if keep_row is None or drop_row is None:
                if own_transaction:
                    conn.rollback()
                raise ValueError(f"Заметка не найдена: keep={keep_note_id}, drop={drop_note_id}")

            # a) notes — дубль помечается архивным, основная остаётся без изменений.
            conn.execute(
                """
                UPDATE notes
                SET is_archived = 1, updated_at = datetime('now')
                WHERE note_id = ?
                """,
                (drop_note_id,),
            )

            # b) note_links — все связи дубля переназначаются на основную заметку.
            drop_links = conn.execute(
                """
                SELECT source_note_id, target_note_id, link_type
                FROM note_links
                WHERE source_note_id = ? OR target_note_id = ?
                """,
                (drop_note_id, drop_note_id),
            ).fetchall()

            links_moved = 0
            for row in drop_links:
                src = (
                    keep_note_id if row["source_note_id"] == drop_note_id else row["source_note_id"]
                )
                tgt = (
                    keep_note_id if row["target_note_id"] == drop_note_id else row["target_note_id"]
                )
                link_type = row["link_type"]

                # Удаляем исходную строку (она ссылается на дубль).
                conn.execute(
                    """
                    DELETE FROM note_links
                    WHERE source_note_id = ? AND target_note_id = ? AND link_type = ?
                    """,
                    (row["source_note_id"], row["target_note_id"], link_type),
                )
                if src == tgt:
                    # После переназначения получилась само-ссылка — не восстанавливаем.
                    links_moved += 1
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO note_links
                        (source_note_id, target_note_id, link_type)
                    VALUES (?, ?, ?)
                    """,
                    (src, tgt, link_type),
                )
                links_moved += 1

            # c) note_raw_content — если у дубля есть контент, а у основной нет,
            # копируем его в основную; запись дубля удаляется.
            raw_content_moved = False
            keep_raw = conn.execute(
                "SELECT 1 FROM note_raw_content WHERE note_id = ?", (keep_note_id,)
            ).fetchone()
            drop_raw = conn.execute(
                "SELECT * FROM note_raw_content WHERE note_id = ?", (drop_note_id,)
            ).fetchone()
            if drop_raw is not None and keep_raw is None:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO note_raw_content
                        (note_id, raw_content, source_id, external_id,
                         canonical_url, raw_hash, created_at, updated_at)
                    SELECT
                        ?, raw_content, source_id, external_id,
                        canonical_url, raw_hash, created_at, datetime('now')
                    FROM note_raw_content
                    WHERE note_id = ?
                    """,
                    (keep_note_id, drop_note_id),
                )
                raw_content_moved = True
            conn.execute("DELETE FROM note_raw_content WHERE note_id = ?", (drop_note_id,))

            # d) notes_fts — удаляем дубль из поисковой проекции.
            drop_fts = conn.execute(
                "SELECT 1 FROM notes_fts WHERE note_id = ?", (drop_note_id,)
            ).fetchone()
            fts_entries_removed = 0
            if drop_fts:
                conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (drop_note_id,))
                fts_entries_removed = 1

            if own_transaction:
                conn.commit()
        except Exception:
            if own_transaction:
                conn.rollback()
            raise

        return {
            "kept_note_id": keep_note_id,
            "dropped_note_id": drop_note_id,
            "links_moved": links_moved,
            "raw_content_moved": raw_content_moved,
            "fts_entries_removed": fts_entries_removed,
        }

    def save_generation_log(
        self,
        note_id: str | None,
        operation: str,
        model: str,
        *,
        prompt_name: str | None = None,
        prompt_version: int | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: float = 0.0,
        cost_usd: float = 0.0,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        """Записывает метаданные одной генерации (модель, промпт, токены,
        задержка, стоимость) в generation_log."""
        allowed = ("summarize", "answer", "insights")
        if operation not in allowed:
            raise ValueError(f"Недопустимая операция: {operation}")
        c = conn or self.connect()
        own = conn is None
        try:
            if own:
                c.execute("BEGIN IMMEDIATE")
            cur = c.execute(
                """
                INSERT INTO generation_log
                    (note_id, operation, model, prompt_name, prompt_version,
                     prompt_tokens, completion_tokens, latency_ms, cost_usd, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                """,
                (
                    note_id,
                    operation,
                    model,
                    prompt_name,
                    prompt_version,
                    int(prompt_tokens or 0),
                    int(completion_tokens or 0),
                    float(latency_ms or 0.0),
                    float(cost_usd or 0.0),
                ),
            )
            if own:
                c.commit()
            return int(cur.lastrowid or 0)
        except Exception:
            if own:
                c.rollback()
            raise

    def rebuild_fts(self, vault_path: Path | None = None) -> int:
        """Перестраивает notes_fts из файлов vault (frontmatter + контент).

        Используется при восстановлении после частичного сбоя или при
        миграции: все старые записи FTS удаляются, затем вставляются данные
        из .md файлов vault. Возвращает количество проиндексированных заметок.

        Если vault_path не указан, метод пытается прочитать из notes_fts (fallback
        для обратной совместимости), но это не восстановит контент, если FTS пуст.
        """
        import hashlib

        from kb_agent.config import AppConfig
        from kb_agent.storage.vault import VaultManager

        conn = self.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM notes_fts")

            if vault_path is not None:
                # Читаем заметки из vault файлов
                vault_config = AppConfig(vault_path=vault_path)
                vault = VaultManager(vault_config)
                indexed = 0
                for path in sorted(vault.list_notes()):
                    parsed = vault.parse_note(path)
                    note_id = (
                        parsed["note_id"]
                        or hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
                    )
                    conn.execute(
                        """
                        INSERT INTO notes_fts (note_id, title, tags, topic, content)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            note_id,
                            parsed["title"],
                            parsed["tags"],
                            parsed["topic"],
                            parsed["content"],
                        ),
                    )
                    indexed += 1
                conn.commit()
                return indexed
            else:
                cur = conn.execute(
                    """
                    INSERT INTO notes_fts (note_id, title, tags, topic, content)
                    SELECT note_id, title, COALESCE(tags, ''), COALESCE(topic, ''), COALESCE(content, '')
                    FROM notes
                    WHERE COALESCE(is_archived, 0) = 0
                    """
                )
                conn.commit()
                return cur.rowcount
        except Exception:
            conn.rollback()
            raise

    @staticmethod
    def _build_fts_query(query: str) -> str | None:
        """Экранирует запрос для FTS5: оставляет только слова, соединяет через OR.

        Операторы FTS5 (", *, -, NEAR") и прочий синтаксис в запрос не попадают.
        """
        words = _WORD_RE.findall(query or "")
        if not words:
            return None
        from kb_agent.utils.stemmer import stem_word

        terms: list[str] = []
        for word in words:
            stem = stem_word(word)
            # Стеммированное слово ищем префиксом: "нейросет"* находит
            # нейросети/нейросеть/нейросетей без переиндексации (FTS5 prefix).
            if stem != word.lower() and len(stem) >= 3:
                terms.append(f'"{stem}"*')
            else:
                terms.append(f'"{word}"')
        return " OR ".join(terms)

    @staticmethod
    def _build_filters(
        *,
        source_id: str | None,
        topic: str | None,
        tags: list[str] | None,
        date_from: str | None,
        date_to: str | None,
        include_archived: bool,
        include_private: bool,
    ) -> tuple[list[str], list[object]]:
        """Строит дополнительные условия выборки и их параметры.

        Условия накладываются на каноническую таблицу ``notes`` (проекция
        ``notes_fts`` rebuildable, метаданные provenance хранятся там).
        """
        conditions: list[str] = []
        params: list[object] = []
        if source_id is not None:
            conditions.append("n.source_id = ?")
            params.append(source_id)
        if topic is not None:
            conditions.append("n.topic = ?")
            params.append(topic)
        if tags:
            for tag in tags:
                if not tag.strip():
                    continue
                # tags хранятся как "тэг1,тэг2"; ищем целевой тег с запятыми по краям,
                # добавляя фиктивные запятые вокруг значения столбца.
                conditions.append("',' || COALESCE(n.tags, '') || ',' LIKE ?")
                params.append(f"%,{tag.strip()},%")
        if date_from is not None:
            conditions.append("date(n.created_at) >= date(?)")
            params.append(date_from)
        if date_to is not None:
            conditions.append("date(n.created_at) <= date(?)")
            params.append(date_to)
        if not include_archived:
            conditions.append("(n.is_archived = 0 OR n.is_archived IS NULL)")
        if not include_private:
            conditions.append("(n.is_private = 0 OR n.is_private IS NULL)")
        return conditions, params

    def search(
        self,
        query: str,
        limit: int = 10,
        *,
        source_id: str | None = None,
        topic: str | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        offset: int = 0,
    ) -> list[dict]:
        conn = self.connect()
        # Ограничиваем размер выдачи: защита от выкачивания всей базы в контекст LLM.
        try:
            limit = max(1, min(int(limit), 20))
        except (TypeError, ValueError):
            limit = 10

        fts_query = self._build_fts_query(query)
        if fts_query is None:
            return []

        conditions, filter_params = self._build_filters(
            source_id=source_id,
            topic=topic,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
        )
        params: list[object] = [fts_query, *filter_params]

        # Строим WHERE-клаузу безопасно: базовое условие MATCH + дополнительные фильтры
        base_where = "notes_fts MATCH ?"
        if conditions:
            where_clause = "WHERE " + base_where + " AND " + " AND ".join(conditions)
        else:
            where_clause = "WHERE " + base_where

        try:
            rows = conn.execute(
                f"""
                SELECT f.note_id, f.title, f.tags, f.topic, f.content, f.rank,
                       n.canonical_url, n.source_id, n.external_id, n.file_path,
                       n.content_hash, n.revision, n.is_private, n.is_archived,
                       n.key_claims, n.confidence
                FROM notes_fts f
                LEFT JOIN notes n ON n.note_id = f.note_id
                {where_clause}
                ORDER BY rank
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            # Некорректный с точки зрения FTS5 запрос не должен ронять CLI/MCP.
            logger.warning("FTS-запрос отклонён (%s): %s", fts_query, exc)
            return []
        return [dict(row) for row in rows]

    def count(
        self,
        query: str,
        *,
        source_id: str | None = None,
        topic: str | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
    ) -> int:
        """Возвращает общее число заметок, подходящих под запрос и фильтры.

        Используется, чтобы отдавать честное значение ``total`` в MCP-ответе
        (раньше оно вычислялось приблизительно и ломало пагинацию клиента).
        """
        conn = self.connect()
        fts_query = self._build_fts_query(query)
        if fts_query is None:
            return 0

        conditions, filter_params = self._build_filters(
            source_id=source_id,
            topic=topic,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
        )
        params: list[object] = [fts_query, *filter_params]

        base_where = "notes_fts MATCH ?"
        if conditions:
            where_clause = "WHERE " + base_where + " AND " + " AND ".join(conditions)
        else:
            where_clause = "WHERE " + base_where

        try:
            row = conn.execute(
                f"""
                SELECT COUNT(*) AS total
                FROM notes_fts f
                LEFT JOIN notes n ON n.note_id = f.note_id
                {where_clause}
                """,
                params,
            ).fetchone()
        except sqlite3.OperationalError as exc:
            logger.warning("FTS-запрос отклонён (%s): %s", fts_query, exc)
            return 0
        return int(row["total"]) if row else 0

    def get_note(self, note_id: str) -> dict | None:
        """Возвращает заметку по ID.

        Метаданные берутся из канонической таблицы ``notes``, содержимое —
        из FTS-проекции ``notes_fts`` (единственного хранилища контента).
        """
        conn = self.connect()
        row = conn.execute(
            """
            SELECT n.note_id, n.title, n.tags, n.topic, n.source_id, n.external_id,
                   n.canonical_url, n.file_path, n.content_hash, n.revision,
                   n.created_at, n.updated_at, n.is_private, n.is_archived,
                   n.key_claims, n.confidence, f.content
            FROM notes n
            LEFT JOIN notes_fts f ON f.note_id = n.note_id
            WHERE n.note_id = ?
            LIMIT 1
            """,
            (note_id,),
        ).fetchone()
        return dict(row) if row else None

    # ---- Структурированные факты и сущности (P3, P2-D) ----

    def save_note_facts(
        self,
        note_id: str,
        entities: list[str] | list[dict] | None = None,
        key_claims: list[str] | None = None,
        confidence: float | None = None,
    ) -> None:
        """Сохраняет entities/key_claims/confidence заметки (идемпотентно).

        Сущности нормализуются (strip, дедупликация без учёта регистра) и
        связываются с заметкой через note_entities; прежние связи заметки
        заменяются новым набором. confidence ограничивается диапазоном 0..1.
        """
        import json as _json

        conn = self.connect()
        normalized: list[tuple[str, str | None]] = []
        seen: set[str] = set()
        for item in entities or []:
            if isinstance(item, dict):
                name = str(item.get("name") or "").strip()
                etype = item.get("type")
                # Тип по умолчанию — не NULL: UNIQUE(name, type) иначе не срабатывает.
                etype = str(etype).strip() if etype else "concept"
            else:
                name = str(item).strip()
                etype = "concept"
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            normalized.append((name, etype))
        claims = [str(c).strip() for c in (key_claims or []) if str(c).strip()]
        clamped = None
        if confidence is not None:
            try:
                clamped = max(0.0, min(1.0, float(confidence)))
            except (TypeError, ValueError):
                clamped = None
        conn.execute(
            "UPDATE notes SET key_claims = ?, confidence = ? WHERE note_id = ?",
            (_json.dumps(claims, ensure_ascii=False), clamped, note_id),
        )
        conn.execute("DELETE FROM note_entities WHERE note_id = ?", (note_id,))
        for name, etype in normalized:
            conn.execute(
                """
                INSERT INTO entities (name, type, canonical_name) VALUES (?, ?, ?)
                ON CONFLICT(name, type) DO NOTHING
                """,
                (name, etype, name),
            )
            row = conn.execute(
                "SELECT id FROM entities WHERE name = ? AND type IS ?",
                (name, etype),
            ).fetchone()
            if row is not None:
                conn.execute(
                    "INSERT OR IGNORE INTO note_entities (note_id, entity_id) VALUES (?, ?)",
                    (note_id, row["id"]),
                )
        conn.commit()

    def get_note_facts(self, note_id: str) -> dict:
        """Возвращает {entities: [{name,type}], key_claims: [...], confidence}."""
        import json as _json

        conn = self.connect()
        row = conn.execute(
            "SELECT key_claims, confidence FROM notes WHERE note_id = ?", (note_id,)
        ).fetchone()
        claims: list[str] = []
        confidence: float | None = None
        if row is not None:
            try:
                parsed = _json.loads(row["key_claims"] or "[]")
                if isinstance(parsed, list):
                    claims = [str(c) for c in parsed]
            except (ValueError, TypeError):
                claims = []
            if row["confidence"] is not None:
                confidence = float(row["confidence"])
        entity_rows = conn.execute(
            """
            SELECT e.name, e.type FROM note_entities ne
            JOIN entities e ON e.id = ne.entity_id
            WHERE ne.note_id = ? ORDER BY e.name ASC
            """,
            (note_id,),
        ).fetchall()
        return {
            "entities": [{"name": r["name"], "type": r["type"]} for r in entity_rows],
            "key_claims": claims,
            "confidence": confidence,
        }

    def get_notes_by_entity(
        self,
        name: str,
        limit: int = 20,
        *,
        include_private: bool = False,
    ) -> list[dict]:
        """Заметки, связанные с сущностью по имени (без учёта регистра)."""
        conn = self.connect()
        priv_clause = "" if include_private else "AND COALESCE(n.is_private, 0) = 0"
        rows = conn.execute(
            f"""
            SELECT n.note_id, n.title, n.topic, n.tags, n.created_at
            FROM note_entities ne
            JOIN entities e ON e.id = ne.entity_id
            JOIN notes n ON n.note_id = ne.note_id
            WHERE LOWER(e.name) = LOWER(?)
              AND COALESCE(n.is_archived, 0) = 0
              {priv_clause}
            ORDER BY n.created_at DESC, n.note_id ASC
            LIMIT ?
            """,
            (name.strip(), limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_entities(self, limit: int = 200) -> list[dict]:
        """Список сущностей с числом связанных заметок (частые — первыми)."""
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT e.name, e.type, COUNT(ne.note_id) AS note_count
            FROM entities e
            LEFT JOIN note_entities ne ON ne.entity_id = e.id
            GROUP BY e.id
            ORDER BY note_count DESC, e.name ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_note_links(self, note_id: str) -> list[dict]:
        """Все связи заметки из note_links (исходящие и входящие)."""
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT source_note_id, target_note_id, link_type FROM note_links
            WHERE source_note_id = ? OR target_note_id = ?
            ORDER BY link_type, source_note_id, target_note_id
            """,
            (note_id, note_id),
        ).fetchall()
        return [dict(row) for row in rows]

    def list_notes_by_topic(
        self, topic: str, *, limit: int = 200, include_private: bool = True
    ) -> list[dict]:
        """Заметки одной темы с содержимым (для детектора противоречий)."""
        conn = self.connect()
        sql = """
            SELECT n.note_id, n.title, n.tags, n.topic, n.key_claims, n.confidence,
                   n.created_at, f.content
            FROM notes n
            LEFT JOIN notes_fts f ON f.note_id = n.note_id
            WHERE n.topic = ? AND COALESCE(n.is_archived, 0) = 0
        """
        if not include_private:
            sql += " AND COALESCE(n.is_private, 0) = 0"
        sql += " ORDER BY n.created_at DESC, n.note_id ASC LIMIT ?"
        rows = conn.execute(sql, (topic, limit)).fetchall()
        return [dict(row) for row in rows]

    def get_feedback_averages(self, note_ids: list[str]) -> dict[str, float]:
        """Средняя оценка feedback (1–5) по каждой заметке; 0 не учитывается."""
        if not note_ids:
            return {}
        conn = self.connect()
        result: dict[str, float] = {}
        chunk_size = 400
        for i in range(0, len(note_ids), chunk_size):
            batch = note_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT note_id, AVG(score) AS avg_score, COUNT(*) AS n
                FROM feedback
                WHERE score BETWEEN 1 AND 5 AND note_id IN ({placeholders})
                GROUP BY note_id
                """,
                tuple(batch),
            ).fetchall()
            for r in rows:
                if r["avg_score"] is not None:
                    result[str(r["note_id"])] = float(r["avg_score"])
        return result

    # ---- История дайджестов (P4) ----

    def save_digest(
        self,
        period: str,
        period_start: str | None,
        period_end: str | None,
        file_path: str | None,
        content_hash: str | None,
    ) -> int:
        """Сохраняет запись о сформированном дайджесте. Возвращает id."""
        conn = self.connect()
        cur = conn.execute(
            """
            INSERT INTO digests (period, period_start, period_end, file_path, content_hash)
            VALUES (?, ?, ?, ?, ?)
            """,
            (period, period_start, period_end, file_path, content_hash),
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    def list_digests(self, limit: int = 20) -> list[dict]:
        """История дайджестов (новые первыми)."""
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM digests ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def has_digest_created_on(self, day: str, period: str | None = None) -> bool:
        """Есть ли дайджест, созданный в указанный день (UTC, YYYY-MM-DD).

        Если задан ``period`` — только дайджесты этого периода. Используется
        scheduled-дайджестом в pipeline, чтобы не формировать второй
        дайджест за тот же день при повторных запусках ``process run``.
        """
        conn = self.connect()
        if period is not None:
            row = conn.execute(
                """
                SELECT 1 FROM digests
                WHERE period = ? AND date(created_at) = date(?)
                LIMIT 1
                """,
                (period, day),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT 1 FROM digests
                WHERE date(created_at) = date(?)
                LIMIT 1
                """,
                (day,),
            ).fetchone()
        return row is not None

    def add_link(self, source_note_id: str, target_note_id: str, link_type: str) -> None:
        conn = self.connect()
        conn.execute(
            """
            INSERT OR IGNORE INTO note_links (source_note_id, target_note_id, link_type)
            VALUES (?, ?, ?)
            """,
            (source_note_id, target_note_id, link_type),
        )
        conn.commit()

    def list_notes_by_period(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict]:
        """Возвращает заметки за период, упорядоченные по created_at.

        Не использует FTS5 — подходит для выборки всех заметок за дату
        без поискового запроса (для дайджеста и MOC).
        """
        conn = self.connect()
        conditions: list[str] = []
        params: list[object] = []
        if date_from is not None:
            conditions.append("date(n.created_at) >= date(?)")
            params.append(date_from)
        if date_to is not None:
            conditions.append("date(n.created_at) <= date(?)")
            params.append(date_to)
        if not include_archived:
            conditions.append("(n.is_archived = 0 OR n.is_archived IS NULL)")
        if not include_private:
            conditions.append("(n.is_private = 0 OR n.is_private IS NULL)")
        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)
        try:
            rows = conn.execute(
                f"""
                SELECT n.note_id, n.title, n.tags, n.topic, n.source_id,
                       n.external_id, n.canonical_url, n.file_path,
                       n.created_at, n.updated_at, f.content
                FROM notes n
                LEFT JOIN notes_fts f ON f.note_id = n.note_id
                {where_clause}
                ORDER BY n.created_at DESC, n.note_id DESC
                LIMIT ? OFFSET ?
                """,
                (*params, limit, offset),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            logger.warning("Ошибка выборки заметок за период: %s", exc)
            return []
        return [dict(row) for row in rows]

    def add_feedback(self, note_id: str, score: int, comment: str) -> int:
        conn = self.connect()
        cur = conn.execute(
            """
            INSERT INTO feedback (note_id, score, comment)
            VALUES (?, ?, ?)
            """,
            (note_id, score, comment),
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    def save_prompt(
        self,
        prompt_name: str,
        version: int,
        content: str,
        *,
        prompt_type: str = "search",
        is_active: bool = False,
        approved_by: str | None = None,
        reverted_from: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        c = conn or self.connect()
        own = conn is None
        cur = c.execute(
            """
            INSERT INTO prompt_history (prompt_name, version, content, prompt_type, is_active,
                                        approved_by, reverted_from)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                prompt_name,
                version,
                content,
                prompt_type,
                int(is_active),
                approved_by,
                reverted_from,
            ),
        )
        if own:
            c.commit()
        return int(cur.lastrowid or 0)

    def get_active_prompt(self, prompt_name: str, prompt_type: str | None = None) -> dict | None:
        conn = self.connect()
        if prompt_type is not None:
            row = conn.execute(
                """
                SELECT * FROM prompt_history
                WHERE prompt_name = ? AND is_active = 1 AND prompt_type = ?
                ORDER BY version DESC LIMIT 1
                """,
                (prompt_name, prompt_type),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT * FROM prompt_history
                WHERE prompt_name = ? AND is_active = 1
                ORDER BY version DESC LIMIT 1
                """,
                (prompt_name,),
            ).fetchone()
        return dict(row) if row else None

    def seed_prompt_from_file(
        self, prompt_name: str, prompt_path: Path, prompt_type: str = "search"
    ) -> dict | None:
        """Заводит версию 1 промпта из файла, если активной версии ещё нет.

        Нужен, чтобы `prompt_history` не оставалась пустой: без этого
        `self-improve rollback` и MCP `kb_revert_prompt` нечего откатывать.
        """
        if self.get_active_prompt(prompt_name, prompt_type=prompt_type):
            return None
        prompt_path = Path(prompt_path)
        if not prompt_path.exists():
            logger.warning("Файл промпта не найден: %s", prompt_path)
            return None
        try:
            content = prompt_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            logger.warning("Не удалось прочитать промпт %s: %s", prompt_path, exc)
            return None
        if not content:
            return None
        self.save_prompt(
            prompt_name=prompt_name,
            version=1,
            content=content,
            prompt_type=prompt_type,
            is_active=True,
            approved_by="system",
        )
        logger.info("Промпт %s импортирован в prompt_history как версия 1", prompt_name)
        return self.get_active_prompt(prompt_name, prompt_type=prompt_type)

    def seed_prompt_from_text(
        self,
        prompt_name: str,
        content: str,
        prompt_type: str = "search",
    ) -> dict | None:
        """Заводит версию 1 промпта из строки, если активной версии ещё нет.

        Аналог ``seed_prompt_from_file``, но принимает содержимое промпта
        напрямую (для чтения из упакованных ресурсов через importlib.resources).
        """
        if self.get_active_prompt(prompt_name, prompt_type=prompt_type):
            return None
        content = (content or "").strip()
        if not content:
            return None
        self.save_prompt(
            prompt_name=prompt_name,
            version=1,
            content=content,
            prompt_type=prompt_type,
            is_active=True,
            approved_by="system",
        )
        logger.info(
            "Промпт %s (тип %s) импортирован в prompt_history как версия 1 из текста",
            prompt_name,
            prompt_type,
        )
        return self.get_active_prompt(prompt_name, prompt_type=prompt_type)

    def is_processed(self, key: str) -> bool:
        conn = self.connect()
        row = conn.execute("SELECT 1 FROM processed WHERE key = ?", (key,)).fetchone()
        return row is not None

    def mark_processed_key(self, key: str) -> None:
        conn = self.connect()
        conn.execute("INSERT OR IGNORE INTO processed (key) VALUES (?)", (key,))
        conn.commit()

    # ---- Управление источниками (Этап 4, write-операции) ----

    def add_source(
        self,
        source_id: str,
        source_type: str,
        channel: str,
        enabled: bool = True,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        """Добавляет новый источник. Возвращает ID записи или None, если уже существует."""
        c = conn or self.connect()
        own = conn is None
        try:
            cur = c.execute(
                """
                INSERT INTO sources (source_id, source_type, channel, enabled)
                VALUES (?, ?, ?, ?)
                """,
                (source_id, source_type, channel, int(enabled)),
            )
            if own:
                c.commit()
            return cur.lastrowid
        except sqlite3.IntegrityError:
            if own:
                c.rollback()
            return None

    def get_source(self, source_id: str) -> dict | None:
        conn = self.connect()
        row = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        return dict(row) if row else None

    def list_sources(self, enabled_only: bool = False) -> list[dict]:
        conn = self.connect()
        if enabled_only:
            rows = conn.execute(
                "SELECT * FROM sources WHERE enabled = 1 ORDER BY added_at"
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM sources ORDER BY added_at").fetchall()
        return [dict(row) for row in rows]

    def set_source_enabled(
        self, source_id: str, enabled: bool, conn: sqlite3.Connection | None = None
    ) -> bool:
        c = conn or self.connect()
        own = conn is None
        cur = c.execute(
            """
            UPDATE sources
            SET enabled = ?, updated_at = datetime('now')
            WHERE source_id = ?
            """,
            (int(enabled), source_id),
        )
        if own:
            c.commit()
        return cur.rowcount > 0

    def remove_source(self, source_id: str, conn: sqlite3.Connection | None = None) -> bool:
        c = conn or self.connect()
        own = conn is None
        cur = c.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))
        if own:
            c.commit()
        return cur.rowcount > 0

    # ---- Память агента (kb_remember / kb_recall / kb_forget) ----

    def add_memory(
        self,
        content: str,
        tags: str = "",
        importance: int = 3,
        session_id: str | None = None,
        source: str = "agent",
        ttl_days: int | None = None,
    ) -> str:
        """Сохраняет факт в agent_memories (+ memories_fts). Возвращает memory_id."""
        import uuid
        from datetime import datetime, timedelta, timezone

        c = self.connect()
        memory_id = uuid.uuid4().hex
        expires_at = None
        if ttl_days and ttl_days > 0:
            expires_at = (datetime.now(timezone.utc) + timedelta(days=ttl_days)).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
        importance = max(1, min(5, importance))
        c.execute(
            """
            INSERT INTO agent_memories
                (memory_id, content, tags, importance, session_id, source, ttl_days, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (memory_id, content, tags, importance, session_id, source, ttl_days, expires_at),
        )
        c.execute(
            "INSERT INTO memories_fts (memory_id, content, tags) VALUES (?, ?, ?)",
            (memory_id, content, tags),
        )
        c.commit()
        if session_id:
            self.touch_session(session_id)
        return memory_id

    def touch_session(self, session_id: str) -> None:
        """Создаёт/обновляет метаданные сессии агента (P4 memory 2.0)."""
        conn = self.connect()
        conn.execute(
            """
            INSERT INTO agent_sessions (session_id, started_at, last_seen_at, message_count)
            VALUES (?, datetime('now'), datetime('now'), 1)
            ON CONFLICT(session_id) DO UPDATE SET
                last_seen_at = datetime('now'),
                message_count = message_count + 1
            """,
            (session_id,),
        )
        conn.commit()

    def get_session(self, session_id: str) -> dict | None:
        """Метаданные сессии агента или None."""
        conn = self.connect()
        row = conn.execute(
            "SELECT * FROM agent_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return dict(row) if row else None

    def save_session_summary(self, session_id: str, summary: str) -> None:
        """Сохраняет суммаризацию сессии (создаёт сессию при необходимости)."""
        conn = self.connect()
        conn.execute(
            """
            INSERT INTO agent_sessions (session_id, started_at, last_seen_at, message_count, summary)
            VALUES (?, datetime('now'), datetime('now'), 0, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                last_seen_at = datetime('now'),
                summary = excluded.summary
            """,
            (session_id, summary),
        )
        conn.execute(
            "UPDATE agent_sessions SET summarized_count = message_count WHERE session_id = ?",
            (session_id,),
        )
        conn.commit()

    def list_sessions(self, limit: int = 100) -> list[dict]:
        """Все сессии агента (недавние первыми) для авто-суммаризации."""
        conn = self.connect()
        rows = conn.execute(
            "SELECT * FROM agent_sessions ORDER BY last_seen_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def recall_memories(
        self,
        query: str,
        session_id: str | None = None,
        limit: int = 5,
        min_importance: int = 1,
    ) -> list[dict]:
        """Возвращает релевантные воспоминания (FTS по content/tags, затем LIKE-fallback)."""
        c = self.connect()

        rows: list[sqlite3.Row] = []
        words = [w for w in query.split() if len(w) > 2]

        if words:
            # FTS5 MATCH: каждое слово в кавычках для защиты от спецсимволов
            match_query = " ".join(f'"{w}"' for w in words)
            sql = """
                SELECT m.* FROM memories_fts f
                JOIN agent_memories m ON m.memory_id = f.memory_id
                WHERE f MATCH ?
                  AND (m.expires_at IS NULL OR m.expires_at > datetime('now'))
                  AND m.importance >= ?
            """
            params: list = [match_query, min_importance]
            if session_id:
                sql += " AND m.session_id = ?"
                params.append(session_id)
            sql += " ORDER BY m.importance DESC, m.created_at DESC LIMIT ?"
            params.append(limit)
            try:
                rows = c.execute(sql, params).fetchall()
            except sqlite3.OperationalError:
                rows = []

        if not rows:
            # Fallback: LIKE-поиск (или последние записи при пустом запросе).
            conditions = ["(expires_at IS NULL OR expires_at > datetime('now'))"]
            params2: list = []
            if words:
                like_parts = []
                for w in words:
                    like_parts.append("(content LIKE ? OR tags LIKE ?)")
                    params2.extend([f"%{w}%", f"%{w}%"])
                conditions.append("(" + " OR ".join(like_parts) + ")")
            if session_id:
                conditions.append("session_id = ?")
                params2.append(session_id)
            conditions.append("importance >= ?")
            params2.append(min_importance)
            params2.append(limit)
            sql = (
                "SELECT * FROM agent_memories WHERE "
                + " AND ".join(conditions)
                + " ORDER BY importance DESC, created_at DESC LIMIT ?"
            )
            rows = c.execute(sql, params2).fetchall()

        return [dict(row) for row in rows]

    def list_memories(
        self,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        """Список воспоминаний (опционально фильтр по сессии)."""
        c = self.connect()
        if session_id:
            rows = c.execute(
                """
                SELECT * FROM agent_memories
                WHERE session_id = ?
                AND (expires_at IS NULL OR expires_at > datetime('now'))
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (session_id, limit),
            ).fetchall()
        else:
            rows = c.execute(
                """
                SELECT * FROM agent_memories
                WHERE (expires_at IS NULL OR expires_at > datetime('now'))
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def forget_memory(self, memory_id: str) -> bool:
        """Удаляет воспоминание по memory_id. Возвращает True если было удалено."""
        c = self.connect()
        cur = c.execute("DELETE FROM agent_memories WHERE memory_id = ?", (memory_id,))
        c.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
        c.commit()
        return cur.rowcount > 0

    def cleanup_expired_memories(self) -> int:
        """Удаляет истёкшие воспоминания. Возвращает число удалённых."""
        c = self.connect()
        cur = c.execute(
            "DELETE FROM agent_memories WHERE expires_at IS NOT NULL AND expires_at <= datetime('now')"
        )
        c.execute(
            "DELETE FROM memories_fts WHERE memory_id NOT IN (SELECT memory_id FROM agent_memories)"
        )
        c.commit()
        return cur.rowcount

    # ---- Предложения самоулучшения (Этап 5) ----

    def save_proposal(
        self,
        proposal_id: str,
        target: str,
        target_name: str,
        current_version: int | None,
        proposed_version: int | None,
        diff: str,
        reason: str,
        eval_set_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        """Сохраняет предложение улучшения в таблицу prompt_proposals."""
        c = conn or self.connect()
        own = conn is None
        try:
            c.execute(
                """
                INSERT INTO prompt_proposals
                    (proposal_id, target, target_name, current_version, proposed_version,
                     diff, reason, status, eval_set_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', ?)
                """,
                (
                    proposal_id,
                    target,
                    target_name,
                    current_version,
                    proposed_version,
                    diff,
                    reason,
                    eval_set_id,
                ),
            )
            if own:
                c.commit()
        except Exception:
            if own:
                c.rollback()
            raise

    def get_proposal(self, proposal_id: str) -> dict | None:
        """Возвращает предложение по ID или None."""
        conn = self.connect()
        row = conn.execute(
            "SELECT * FROM prompt_proposals WHERE proposal_id = ?",
            (proposal_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_proposals(self, status: str = "proposed") -> list[dict]:
        """Возвращает список предложений со статусом ``status``."""
        allowed = ("proposed", "confirmed", "applied", "rejected", "failed")
        if status not in allowed:
            raise ValueError(f"Недопустимый статус: {status}")
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT * FROM prompt_proposals
            WHERE status = ?
            ORDER BY created_at DESC
            """,
            (status,),
        ).fetchall()
        return [dict(row) for row in rows]

    # Поля, которые разрешается обновлять через update_proposal.
    # Защита от SQL injection: имена полей подставляются в запрос напрямую,
    # поэтому они должны быть из жёсткого allowlist.
    ALLOWED_PROPOSAL_FIELDS: ClassVar[set[str]] = {
        "status",
        "test_passed",
        "confirmed_at",
        "applied_at",
        "reason",
        "eval_set_id",
        "confirmed_by",
    }

    def update_proposal(
        self,
        proposal_id: str,
        conn: sqlite3.Connection | None = None,
        **fields: object,
    ) -> bool:
        """Обновляет поля предложения (status, test_passed, confirmed_at и т.п.)."""
        if not fields:
            return False
        invalid = set(fields) - self.ALLOWED_PROPOSAL_FIELDS
        if invalid:
            raise ValueError(f"Недопустимые поля для обновления предложения: {invalid}")
        c = conn or self.connect()
        own = conn is None
        try:
            set_clause = ", ".join(f"{k} = ?" for k in fields)
            values = list(fields.values()) + [proposal_id]
            cur = c.execute(
                f"UPDATE prompt_proposals SET {set_clause} WHERE proposal_id = ?",
                values,
            )
            if own:
                c.commit()
            return cur.rowcount > 0
        except Exception:
            if own:
                c.rollback()
            raise

    def activate_prompt_version(
        self,
        prompt_name: str,
        version: int,
        confirmed_by: str = "user",
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """Атомарно активирует версию промпта: снимает is_active со старых и
        ставит её на указанную в одной транзакции.

        Возвращает False, если целевая версия не найдена.
        """
        c = conn or self.connect()
        own = conn is None
        try:
            if own:
                c.execute("BEGIN IMMEDIATE")
            target = c.execute(
                """
                SELECT 1 FROM prompt_history
                WHERE prompt_name = ? AND version = ?
                """,
                (prompt_name, version),
            ).fetchone()
            if target is None:
                if own:
                    c.rollback()
                return False
            c.execute(
                "UPDATE prompt_history SET is_active = 0 WHERE prompt_name = ?",
                (prompt_name,),
            )
            c.execute(
                """
                UPDATE prompt_history
                SET is_active = 1
                WHERE prompt_name = ? AND version = ?
                """,
                (prompt_name, version),
            )
            if own:
                c.commit()
            logger.info(
                "Промпт %s: версия %s активирована (подтвердил %s)",
                prompt_name,
                version,
                confirmed_by,
            )
            return True
        except Exception:
            if own:
                c.rollback()
            raise

    def stats(self) -> dict:
        conn = self.connect()
        result: dict = {}
        for table in (
            "raw_queue",
            "notes",
            "note_raw_content",
            "note_embeddings",
            "feedback",
            "prompt_history",
            "generation_log",
            "processed",
            "sources",
            "pending_changes",
        ):
            row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
            result[table] = row["c"] if row else 0
        row = conn.execute("SELECT state, COUNT(*) AS c FROM raw_queue GROUP BY state").fetchall()
        result["queue_by_state"] = {r["state"]: r["c"] for r in row}
        return result

    def save_embedding(
        self,
        note_id: str,
        embedding: list[float],
        model: str,
        dimension: int,
    ) -> None:
        """Сохраняет или обновляет эмбеддинг заметки.

        Эмбеддинг сериализуется в JSON-строку и хранится в колонке ``embedding``.
        """
        import json

        conn = self.connect()
        embedding_json = json.dumps(embedding)
        conn.execute(
            """
            INSERT INTO note_embeddings (note_id, embedding, model, dimension, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(note_id) DO UPDATE SET
                embedding = excluded.embedding,
                model = excluded.model,
                dimension = excluded.dimension,
                updated_at = datetime('now')
            """,
            (note_id, embedding_json, model, dimension),
        )
        conn.commit()

    def get_embedding(self, note_id: str) -> list[float] | None:
        """Возвращает эмбеддинг заметки по note_id или None, если не найден."""
        import json

        conn = self.connect()
        row = conn.execute(
            "SELECT embedding FROM note_embeddings WHERE note_id = ?",
            (note_id,),
        ).fetchone()
        if row is None:
            return None
        return cast(list[float], json.loads(row["embedding"]))

    def list_embeddings(
        self,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[dict]:
        """Возвращает список всех сохранённых эмбеддингов."""
        conn = self.connect()
        rows = conn.execute(
            """
            SELECT note_id, embedding, model, dimension, created_at, updated_at
            FROM note_embeddings
            ORDER BY created_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_embedding(self, note_id: str) -> bool:
        """Удаляет эмбеддинг заметки. Возвращает True, если была удалена хотя бы одна строка."""
        conn = self.connect()
        cur = conn.execute("DELETE FROM note_embeddings WHERE note_id = ?", (note_id,))
        conn.commit()
        return cur.rowcount > 0

    def semantic_search(
        self,
        query_embedding: list[float],
        limit: int = 10,
        min_similarity: float = 0.0,
        include_archived: bool = False,
        include_private: bool = True,
    ) -> list[dict]:
        """Семантический поиск заметок по косинусному сходству эмбеддингов.

        Возвращает список заметок с полями: note_id, title, tags, topic,
        content, similarity, source_id, canonical_url, file_path.
        """
        import json
        import math

        conn = self.connect()

        # Двухфазная выборка: сначала читаем только векторы (без n.content),
        # отбираем top-K note_id, и только затем подгружаем полный текст заметок.
        conditions: list[str] = []
        params: list[object] = []
        if not include_archived:
            conditions.append("(n.is_archived = 0 OR n.is_archived IS NULL)")
        if not include_private:
            conditions.append("(n.is_private = 0 OR n.is_private IS NULL)")
        where_clause = ""
        if conditions:
            where_clause = "WHERE " + " AND ".join(conditions)

        emb_rows = conn.execute(
            f"""
            SELECT e.note_id, e.embedding, e.model
            FROM note_embeddings e
            JOIN notes n ON n.note_id = e.note_id
            {where_clause}
            """,
            params,
        ).fetchall()
        if not emb_rows or limit <= 0:
            return []

        na = math.sqrt(sum(x * x for x in query_embedding))
        if na == 0.0:
            return []

        scored: list[tuple[float, str, str]] = []
        for row in emb_rows:
            stored = json.loads(row["embedding"])
            nb = math.sqrt(sum(y * y for y in stored))
            if nb == 0.0:
                sim = 0.0
            else:
                dot = sum(x * y for x, y in zip(query_embedding, stored))
                sim = dot / (na * nb)
            if sim < min_similarity:
                continue
            scored.append((sim, str(row["note_id"]), str(row["model"] or "")))

        if not scored:
            return []

        scored.sort(key=lambda item: item[0], reverse=True)
        top_scored = scored[:limit]
        top_ids = [note_id for _, note_id, _ in top_scored]
        placeholders = ",".join("?" for _ in top_ids)
        note_rows = conn.execute(
            f"""
            SELECT note_id, title, tags, topic, source_id,
                   canonical_url, file_path, content,
                   key_claims, confidence
            FROM notes
            WHERE note_id IN ({placeholders})
            """,
            top_ids,
        ).fetchall()
        notes_by_id = {str(r["note_id"]): r for r in note_rows}

        top: list[dict] = []
        for sim, note_id, model_name in top_scored:
            note_row = notes_by_id.get(note_id)
            if note_row is None:
                continue
            top.append(
                {
                    "note_id": note_row["note_id"],
                    "title": note_row["title"],
                    "tags": note_row["tags"],
                    "topic": note_row["topic"],
                    "content": note_row["content"],
                    "similarity": round(sim, 4),
                    "source_id": note_row["source_id"],
                    "canonical_url": note_row["canonical_url"],
                    "file_path": note_row["file_path"],
                    "model": model_name,
                    "key_claims": note_row["key_claims"],
                    "confidence": note_row["confidence"],
                }
            )
        for item in top:
            item["entities"] = [
                e["name"] for e in self.get_note_facts(str(item["note_id"]))["entities"]
            ]
        return top
