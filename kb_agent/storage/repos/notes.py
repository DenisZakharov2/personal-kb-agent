"""NotesRepository — таблицы ``notes``, ``notes_fts``, ``note_raw_content`` (Трек B1).

Методы: index_note, remove_from_index, save_raw_content, get_raw_content,
get_note_by_external, set_note_archived, merge_notes, rebuild_fts, search,
count, get_note, list_notes_by_topic.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from kb_agent.storage.db import Database
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.stemmer import stem_word

logger = setup_logger("kb_agent.storage.repos.notes")

_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


class NotesRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ---------------------------------------------------------------- index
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
        """Индексирует заметку в notes + notes_fts в одной транзакции."""
        c = conn or self.db.connect()
        own = conn is None
        try:
            if own:
                c.execute("BEGIN IMMEDIATE")
            existing = c.execute(
                "SELECT content_hash, revision FROM notes WHERE note_id = ?",
                (note_id,),
            ).fetchone()
            if (
                existing is not None
                and existing["content_hash"] is not None
                and existing["content_hash"] == content_hash
            ):
                # Контент не изменился, но метаданные (title, tags, topic, is_private, …)
                # могли измениться — обновляем их в notes, не трогая content/content_hash.
                c.execute(
                    """
                    UPDATE notes
                    SET title = ?,
                        tags = ?,
                        topic = ?,
                        source_id = ?,
                        external_id = ?,
                        canonical_url = ?,
                        file_path = ?,
                        is_private = ?,
                        is_archived = ?,
                        updated_at = datetime('now')
                    WHERE note_id = ?
                    """,
                    (
                        title,
                        tags,
                        topic,
                        source_id,
                        external_id,
                        canonical_url,
                        file_path,
                        is_private,
                        is_archived,
                        note_id,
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

    # ------------------------------------------------------------- remove
    def remove_from_index(self, note_id: str) -> None:
        """Удаляет заметку из FTS-проекции (запись в notes сохраняется)."""
        conn = self.db.connect()
        conn.execute("DELETE FROM notes_fts WHERE note_id = ?", (note_id,))
        conn.commit()

    # ------------------------------------------------------- raw content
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
        c = conn or self.db.connect()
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

    def get_raw_content(self, note_id: str) -> dict[str, Any] | None:
        conn = self.db.connect()
        row = conn.execute(
            "SELECT * FROM note_raw_content WHERE note_id = ?", (note_id,)
        ).fetchone()
        return dict(row) if row else None

    # ---------------------------------------------------------- by external
    def get_note_by_external(self, source_id: str, external_id: str) -> dict[str, Any] | None:
        conn = self.db.connect()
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

    # ---------------------------------------------------------- archived
    def set_note_archived(self, note_id: str, archived: bool = True) -> bool:
        conn = self.db.connect()
        cur = conn.execute(
            "UPDATE notes SET is_archived = ?, updated_at = datetime('now') WHERE note_id = ?",
            (1 if archived else 0, note_id),
        )
        conn.commit()
        return cur.rowcount > 0

    # ----------------------------------------------------------------- merge
    def merge_notes(
        self,
        keep_note_id: str,
        drop_note_id: str,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        own_transaction = conn is None
        conn = conn or self.db.connect()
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

            conn.execute(
                """
                UPDATE notes
                SET is_archived = 1, updated_at = datetime('now')
                WHERE note_id = ?
                """,
                (drop_note_id,),
            )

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

                conn.execute(
                    """
                    DELETE FROM note_links
                    WHERE source_note_id = ? AND target_note_id = ? AND link_type = ?
                    """,
                    (row["source_note_id"], row["target_note_id"], link_type),
                )
                if src == tgt:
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

    # ------------------------------------------------------------------ rebuild
    def rebuild_fts(self, vault_path: str | None = None) -> int:
        import hashlib as _hashlib

        from kb_agent.config import AppConfig
        from kb_agent.storage.vault import VaultManager

        conn = self.db.connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute("DELETE FROM notes_fts")

            if vault_path is not None:
                vault_config = AppConfig(vault_path=Path(vault_path))
                vault = VaultManager(vault_config)
                indexed = 0
                for path in sorted(vault.list_notes()):
                    parsed = vault.parse_note(path)
                    note_id = (
                        parsed["note_id"]
                        or _hashlib.sha256(str(path).encode("utf-8")).hexdigest()[:16]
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

    # ----------------------------------------------------------- helpers
    @staticmethod
    def _build_fts_query(query: str) -> str | None:
        words = _WORD_RE.findall(query or "")
        if not words:
            return None
        terms: list[str] = []
        for word in words:
            stem = stem_word(word)
            if stem != word.lower() and len(stem) >= 3:
                terms.append(f'"{stem}"*')
            else:
                terms.append(f'"{word}"')
        return " OR ".join(terms)

    @staticmethod
    def _escape_like(value: str) -> str:
        """Экранирует спецсимволы LIKE в порядке: \\ → \\\\, % → \\%, _ → \\_."""
        value = value.replace("\\", "\\\\")
        value = value.replace("%", "\\%")
        value = value.replace("_", "\\_")
        return value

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
                tag = tag.strip().lower()
                if not tag:
                    continue
                # Экранируем спецсимволы LIKE (\ , %, _), иначе тег со спецсимволами
                # ломает шаблон. Добавляем ESCAPE '\', иначе обратный слэш в SQLite
                # не воспринимается как escape-символ.
                tag_esc = NotesRepository._escape_like(tag)
                # Нормализуем пробелы вокруг запятых и регистр обеих сторон сравнения:
                # храним теги в нижнем регистре без пробелов, шаблон тоже приводим к
                # нижнему регистру и без пробелов.
                conditions.append(
                    "',' || REPLACE(LOWER(COALESCE(n.tags, '')), ' ', '') || ',' LIKE ? ESCAPE '\\'"
                )
                params.append(f"%,{tag_esc},%")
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

    # ------------------------------------------------------------------ search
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
    ) -> list[dict[str, Any]]:
        conn = self.db.connect()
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
            logger.warning("FTS-запрос отклонён (%s): %s", fts_query, exc)
            return []
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------- count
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
        conn = self.db.connect()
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

    # ------------------------------------------------------------------ get
    def get_note(self, note_id: str) -> dict[str, Any] | None:
        conn = self.db.connect()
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

    # ---------------------------------------------------------- by topic
    def list_notes_by_topic(
        self, topic: str, *, limit: int = 200, include_private: bool = True
    ) -> list[dict[str, Any]]:
        conn = self.db.connect()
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

    # ---------------------------------------------------------- by period
    def list_notes_by_period(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Возвращает заметки за период, упорядоченные по created_at."""
        conn = self.db.connect()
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
        return [dict(row) for row in rows]
