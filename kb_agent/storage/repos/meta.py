"""MetaRepository — источники, фидбэк, промпты, дайджесты, предложения, статистика (Трек B1).

Методы: save_generation_log, get_feedback_averages, save_digest, list_digests,
has_digest_created_on, add_feedback, save_prompt, get_active_prompt,
seed_prompt_from_file, seed_prompt_from_text, is_processed, mark_processed_key,
add_source, get_source, list_sources, set_source_enabled, remove_source,
save_proposal, get_proposal, list_proposals, update_proposal, activate_prompt_version,
stats.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, ClassVar

from kb_agent.storage.db import Database
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.storage.repos.meta")


class MetaRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------- generation log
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
        allowed = ("summarize", "answer", "insights")
        if operation not in allowed:
            raise ValueError(f"Недопустимая операция: {operation}")
        c = conn or self.db.connect()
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

    # ------------------------------------------------------------------- feedback
    def get_feedback_averages(self, note_ids: list[str]) -> dict[str, float]:
        if not note_ids:
            return {}
        conn = self.db.connect()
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

    def add_feedback(self, note_id: str, score: int, comment: str) -> int:
        conn = self.db.connect()
        cur = conn.execute(
            """
            INSERT INTO feedback (note_id, score, comment)
            VALUES (?, ?, ?)
            """,
            (note_id, score, comment),
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    # ------------------------------------------------------------------ digests
    def save_digest(
        self,
        period: str,
        period_start: str | None,
        period_end: str | None,
        file_path: str | None,
        content_hash: str | None,
    ) -> int:
        conn = self.db.connect()
        cur = conn.execute(
            """
            INSERT INTO digests (period, period_start, period_end, file_path, content_hash)
            VALUES (?, ?, ?, ?, ?)
            """,
            (period, period_start, period_end, file_path, content_hash),
        )
        conn.commit()
        return int(cur.lastrowid or 0)

    def list_digests(self, limit: int = 20) -> list[dict[str, Any]]:
        conn = self.db.connect()
        rows = conn.execute(
            "SELECT * FROM digests ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def has_digest_created_on(self, day: str, period: str | None = None) -> bool:
        conn = self.db.connect()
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

    # ---------------------------------------------------------------- prompts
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
        c = conn or self.db.connect()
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

    def get_active_prompt(
        self, prompt_name: str, prompt_type: str | None = None
    ) -> dict[str, Any] | None:
        conn = self.db.connect()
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
    ) -> dict[str, Any] | None:
        """Заводит версию 1 промпта из файла, если активной версии ещё нет."""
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
    ) -> dict[str, Any] | None:
        """Заводит версию 1 промпта из строки."""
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

    # ------------------------------------------------------- processed keys
    def is_processed(self, key: str) -> bool:
        conn = self.db.connect()
        row = conn.execute("SELECT 1 FROM processed WHERE key = ?", (key,)).fetchone()
        return row is not None

    def mark_processed_key(self, key: str) -> None:
        conn = self.db.connect()
        conn.execute("INSERT OR IGNORE INTO processed (key) VALUES (?)", (key,))
        conn.commit()

    # ------------------------------------------------------------- sources
    def add_source(
        self,
        source_id: str,
        source_type: str,
        channel: str,
        enabled: bool = True,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        c = conn or self.db.connect()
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

    def get_source(self, source_id: str) -> dict[str, Any] | None:
        conn = self.db.connect()
        row = conn.execute("SELECT * FROM sources WHERE source_id = ?", (source_id,)).fetchone()
        return dict(row) if row else None

    def list_sources(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        conn = self.db.connect()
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
        c = conn or self.db.connect()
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
        c = conn or self.db.connect()
        own = conn is None
        cur = c.execute("DELETE FROM sources WHERE source_id = ?", (source_id,))
        if own:
            c.commit()
        return cur.rowcount > 0

    # ---------------------------------------------------------- proposals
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
        c = conn or self.db.connect()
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

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        conn = self.db.connect()
        row = conn.execute(
            "SELECT * FROM prompt_proposals WHERE proposal_id = ?",
            (proposal_id,),
        ).fetchone()
        return dict(row) if row else None

    def list_proposals(self, status: str = "proposed") -> list[dict[str, Any]]:
        allowed = ("proposed", "confirmed", "applied", "rejected", "failed")
        if status not in allowed:
            raise ValueError(f"Недопустимый статус: {status}")
        conn = self.db.connect()
        rows = conn.execute(
            """
            SELECT * FROM prompt_proposals
            WHERE status = ?
            ORDER BY created_at DESC
            """,
            (status,),
        ).fetchall()
        return [dict(row) for row in rows]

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
        if not fields:
            return False
        invalid = set(fields) - self.ALLOWED_PROPOSAL_FIELDS
        if invalid:
            raise ValueError(
                f"Недопустимые поля для обновления предложения: {invalid}"
            )
        c = conn or self.db.connect()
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
        """Атомарно активирует версию промпта."""
        c = conn or self.db.connect()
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

    # ------------------------------------------------------------------- stats
    def stats(self) -> dict[str, Any]:
        conn = self.db.connect()
        result: dict[str, Any] = {}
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
        row = conn.execute(
            "SELECT state, COUNT(*) AS c FROM raw_queue GROUP BY state"
        ).fetchall()
        result["queue_by_state"] = {r["state"]: r["c"] for r in row}
        return result
