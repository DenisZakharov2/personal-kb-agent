"""QueueRepository — работа с таблицей ``raw_queue`` (Трек B1).

Методы: enqueue, get_queue_item, get_queue_item_by_external,
update_queue_item_content, set_queue_item_note_id, get_queue_items_without_note_id,
get_next_new, mark_processing, mark_processed, mark_skipped, mark_failed,
claim_next, release_lease, list_queue.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from kb_agent.storage.db import Database


class QueueRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ enqueue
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
        """Добавляет элемент в очередь. Возвращает ID новой записи или None."""
        conn = self.db.connect()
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
            conn.rollback()
            return None

    # ---------------------------------------------------------------- get item
    def get_queue_item(self, queue_id: int) -> dict[str, Any] | None:
        """Возвращает запись raw_queue по id."""
        conn = self.db.connect()
        row = conn.execute("SELECT * FROM raw_queue WHERE id = ?", (queue_id,)).fetchone()
        return dict(row) if row else None

    def get_queue_item_by_external(self, source_id: str, external_id: str) -> dict[str, Any] | None:
        """Возвращает запись raw_queue по паре (source_id, external_id)."""
        conn = self.db.connect()
        row = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE source_id = ? AND external_id = ?
            ORDER BY id DESC LIMIT 1
            """,
            (source_id, external_id),
        ).fetchone()
        return dict(row) if row else None

    # ---------------------------------------------------------- update content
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
        """Обновляет содержимое существующего элемента очереди и возвращает в 'new'."""
        conn = self.db.connect()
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

    # ------------------------------------------------------------- set note_id
    def set_queue_item_note_id(self, queue_id: int, note_id: str) -> None:
        """Сохраняет note_id в записи raw_queue (идемпотентный повтор)."""
        conn = self.db.connect()
        conn.execute(
            "UPDATE raw_queue SET note_id = ? WHERE id = ?",
            (note_id, queue_id),
        )
        conn.commit()

    # ------------------------------------------------------- without note_id
    def get_queue_items_without_note_id(self) -> list[dict[str, Any]]:
        """Элементы processed/failed без сохранённого note_id."""
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE state IN ('processed', 'failed')
              AND note_id IS NULL
            ORDER BY received_at DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    # --------------------------------------------------------------- get new
    def get_next_new(self) -> dict[str, Any] | None:
        """Первый элемент в состоянии 'new'."""
        conn = self.db.connect()
        row = conn.execute(
            """
            SELECT * FROM raw_queue
            WHERE state = 'new'
            ORDER BY received_at ASC
            LIMIT 1
            """
        ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------- mark states
    def mark_processing(self, queue_id: int) -> None:
        conn = self.db.connect()
        conn.execute(
            "UPDATE raw_queue SET state = 'processing' WHERE id = ?",
            (queue_id,),
        )
        conn.commit()

    def mark_processed(self, queue_id: int) -> None:
        conn = self.db.connect()
        conn.execute("UPDATE raw_queue SET state = 'processed' WHERE id = ?", (queue_id,))
        conn.commit()

    def mark_skipped(self, queue_id: int, reason: str) -> None:
        conn = self.db.connect()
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
        """Помечает элемент как failed с планом повторного запуска (экспоненциальный backoff)."""
        conn = self.db.connect()
        if next_retry_at is None and backoff:
            row = conn.execute(
                "SELECT attempts FROM raw_queue WHERE id = ?", (queue_id,)
            ).fetchone()
            current_attempts = int(row["attempts"] or 0) if row else 0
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

    # ----------------------------------------------------------------- claim
    def claim_next(
        self,
        lease_seconds: int = 300,
    ) -> dict[str, Any] | None:
        """Автоматически захватывает задание для обработки (BEGIN IMMEDIATE)."""
        conn = self.db.connect()
        now = datetime.now(timezone.utc).isoformat()

        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                """
                SELECT * FROM raw_queue
                WHERE (
                    state = 'new'
                    OR (
                        state = 'processing'
                        AND lease_expires_at IS NOT NULL
                        AND datetime(lease_expires_at) < datetime(?)
                    )
                    OR (
                        state = 'failed'
                        AND next_retry_at IS NOT NULL
                        AND datetime(next_retry_at) <= datetime(?)
                    )
                )
                ORDER BY datetime(received_at) ASC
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

    # --------------------------------------------------------------- release
    def release_lease(self, queue_id: int) -> None:
        """Освобождает lease, возвращая элемент в состояние 'new'."""
        conn = self.db.connect()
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

    # ------------------------------------------------------------------- list
    def list_queue(self, state: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Возвращает элементы raw_queue, опционально отфильтрованные по состоянию."""
        conn = self.db.connect()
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
