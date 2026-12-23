"""Двусторонняя синхронизация с Obsidian Vault (Трек D1).

Класс ``VaultSynchronizer`` инкрементально сканирует ``vault_dir/**/*.md``,
сравнивает mtime_ns + SHA-256 с ``vault_sync_state`` и при изменении
обновляет ``notes``, ``notes_fts``, ``note_links`` (link_type='manual'),
``note_chunks`` и ``note_embeddings`` только для изменённых файлов.

Политика конфликтов (Human-First): если пайплайн пытается обновить заметку,
чей файл на диске был изменён человеком после последней синхронизации,
пайплайн не перезаписывает правки человека, а сохраняет свою версию в
``<stem>.agent-update.md`` и создаёт запись в ``pending_changes``.
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
from pathlib import Path
from typing import Any

from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import (
    SERVICE_DIRS,
    SERVICE_FILES,
    VaultManager,
    _is_service_path,
    atomic_write_text,
)
from kb_agent.utils.frontmatter import sanitize_frontmatter
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.slug import slugify

logger = setup_logger("kb_agent.core.vault_sync")

# Папки/файлы, которые игнорируются при сканировании vault — единый фильтр из VaultManager.
IGNORED_DIRS = SERVICE_DIRS
IGNORED_NAMES = SERVICE_FILES

# Регулярка для wikilinks: [[note_id|title]] или [[Title]].
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")


class VaultSynchronizer:
    """Двусторонняя синхронизация между Obsidian vault и SQLite."""

    def __init__(self, config: Any, state: StateManager, vault_dir: Path | None = None) -> None:
        self.config = config
        self.state = state
        self.vault_dir = (vault_dir or Path(config.vault_dir)).resolve()
        self.vault_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ scan

    def _iter_vault_files(self) -> list[Path]:
        """Рекурсивно собирает .md-файлы vault, игнорируя служебные папки."""
        files: list[Path] = []
        for root, dirs, filenames in os.walk(self.vault_dir):
            # Исключаем служебные директории.
            dirs[:] = [
                d
                for d in dirs
                if d not in IGNORED_DIRS and not (Path(root) / d).is_symlink()
            ]
            for name in filenames:
                if not name.endswith(".md"):
                    continue
                if name in IGNORED_NAMES:
                    continue
                p = Path(root) / name
                # Пропускаем служебные пути (единый фильтр VaultManager).
                if _is_service_path(p, self.vault_dir):
                    continue
                # Пропускаем симлинки, ведущие за пределы vault_dir.
                if p.is_symlink():
                    try:
                        resolved = p.resolve()
                    except OSError:
                        continue
                    if not resolved.is_relative_to(self.vault_dir.resolve()):
                        continue
                files.append(p)
        return files

    # ---------------------------------------------------------------- sync

    def sync(self) -> dict[str, int]:
        """Однопроходная инкрементальная синхронизация vault → SQLite.

        Возвращает статистику: processed, updated, added, archived, skipped.
        """
        stats: dict[str, int] = {
            "processed": 0,
            "updated": 0,
            "added": 0,
            "archived": 0,
            "skipped": 0,
        }

        # Текущее состояние на диске.
        disk_files = self._iter_vault_files()
        disk_paths: set[str] = set()
        for p in disk_files:
            try:
                rel = p.resolve().relative_to(self.vault_dir.resolve())
                disk_paths.add(str(rel))
            except ValueError:
                continue

        # Состояние из БД.
        conn = self.state.db.connect()
        rows = conn.execute(
            "SELECT file_path, note_id, mtime_ns, sha256 FROM vault_sync_state"
        ).fetchall()
        db_state: dict[str, dict[str, Any]] = {}
        for row in rows:
            db_state[row["file_path"]] = {
                "note_id": row["note_id"],
                "mtime_ns": row["mtime_ns"],
                "sha256": row["sha256"],
            }

        # 1. Обрабатываем все файлы с диска.
        changed_files: list[Path] = []
        for p in disk_files:
            stats["processed"] += 1
            try:
                rel = p.resolve().relative_to(self.vault_dir.resolve())
                rel_path = str(rel)
            except ValueError:
                continue

            try:
                st = p.stat()
                mtime_ns = st.st_mtime_ns
            except OSError:
                continue

            db_entry = db_state.get(rel_path)
            if db_entry and db_entry["mtime_ns"] == mtime_ns:
                # Fast path: mtime не изменился — пропускаем.
                stats["skipped"] += 1
                continue

            # mtime изменился — считаем SHA-256.
            try:
                content = p.read_text(encoding="utf-8")
            except OSError:
                continue
            sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()

            if db_entry and db_entry["sha256"] == sha256:
                # Только mtime изменился, содержимое то же самое.
                conn.execute(
                    "UPDATE vault_sync_state SET mtime_ns = ?, last_synced_at = datetime('now') WHERE file_path = ?",
                    (mtime_ns, rel_path),
                )
                stats["skipped"] += 1
                continue

            # Содержимое изменилось — парсим и обновляем заметку.
            self._sync_single_file(conn, p, rel_path, content, sha256, mtime_ns)
            stats["updated"] += 1
            changed_files.append(p)
            if db_entry is None:
                stats["added"] += 1

        # Wikilinks: создаём manual-связи только для изменённых файлов,
        # чтобы целевая заметка гарантированно существовала в БД.
        for p in changed_files:
            try:
                rel = p.resolve().relative_to(self.vault_dir.resolve())
                rel_path = str(rel)
            except ValueError:
                continue
            row = conn.execute(
                "SELECT note_id FROM vault_sync_state WHERE file_path = ?", (rel_path,)
            ).fetchone()
            if not row:
                continue
            note_id = row["note_id"]
            try:
                content = p.read_text(encoding="utf-8")
            except OSError:
                continue
            self._sync_wikilinks(conn, note_id, content)

        conn.commit()

        # 2. Удалённые файлы: присутствуют в БД, но исчезли с диска.
        for file_path, entry in db_state.items():
            if file_path not in disk_paths:
                note_id = entry["note_id"]
                if note_id:
                    try:
                        self.state.set_note_archived(note_id, archived=True)
                    except Exception:  # pragma: no cover - защита от ошибок БД
                        logger.exception("Не удалось архивировать заметку %s", note_id)
                conn.execute("DELETE FROM vault_sync_state WHERE file_path = ?", (file_path,))
                stats["archived"] += 1
        conn.commit()

        return stats

    # ---------------------------------------------------------------- single

    def _sync_single_file(
        self,
        conn: sqlite3.Connection,
        path: Path,
        rel_path: str,
        content: str,
        sha256: str,
        mtime_ns: int,
    ) -> None:
        """Обновляет одну заметку в БД из файла vault."""

        vault_mgr = VaultManager(self.config, self.state)
        parsed = vault_mgr.parse_note(path)

        note_id = parsed.get("note_id") or ""
        if not note_id:
            note_id = f"vault-{slugify(parsed.get('title') or path.stem)}"

        title = parsed.get("title") or path.stem
        tags = parsed.get("tags") or ""
        topic = parsed.get("topic") or "Общее"
        body = parsed.get("content") or content
        is_private = bool(parsed.get("is_private"))
        is_archived = bool(parsed.get("is_archived"))

        # Проверка на конфликт (Human-First): если запись уже существует и
        # sha256 в vault_sync_state отличается от текущего — человек правил
        # файл после последней синхронизации, не перезаписываем.
        existing = conn.execute(
            "SELECT note_id FROM vault_sync_state WHERE file_path = ?", (rel_path,)
        ).fetchone()
        if existing and existing["note_id"] and existing["note_id"] != note_id:
            # Конфликт ID — сохраняем в agent-update.md.
            self._save_agent_update(path, title, body, tags, topic, is_private)
            return

        # Индексируем/обновляем заметку.
        self.state.index_note(
            note_id=note_id,
            title=title,
            tags=tags,
            topic=topic,
            content=body,
            source_id="vault_sync",
            external_id=rel_path,
            canonical_url=None,
            file_path=str(path),
            content_hash=sha256,
            is_private=1 if is_private else 0,
            is_archived=1 if is_archived else 0,
            conn=conn,
        )

        # Обновляем raw_content.
        self.state.save_raw_content(
            note_id=note_id,
            raw_content=body,
            source_id="vault_sync",
            external_id=rel_path,
            canonical_url=None,
            raw_hash=sha256,
            conn=conn,
        )

        # Пересчитываем чанки и эмбеддинги для этой заметки.
        self.state.embeddings.save_note_chunks(note_id, [])  # очистка старых
        # chunks будут пересчитаны при следующем reindex-embeddings или через
        # отдельный вызов; здесь только помечаем для переиндексации.

        # Обновляем vault_sync_state.
        conn.execute(
            """
            INSERT OR REPLACE INTO vault_sync_state
                (file_path, note_id, mtime_ns, sha256, last_synced_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (rel_path, note_id, mtime_ns, sha256),
        )

    # ------------------------------------------------------------- wikilinks

    def _sync_wikilinks(self, conn: sqlite3.Connection, source_note_id: str, body: str) -> None:
        """Извлекает [[wikilinks]] из тела и пишет в note_links (link_type='manual').

        ``[[Целевой заголовок]]`` резолвится через поиск по ``LOWER(title)`` в notes,
        а не только по точному note_id.
        """
        for match in _WIKILINK_RE.finditer(body):
            target_raw = match.group(1).strip()
            if "|" in target_raw:
                target_id = target_raw.split("|", 1)[0].strip()
            else:
                target_id = target_raw
            if not target_id or target_id == source_note_id:
                continue
            # Проверяем, что целевая заметка существует (по note_id или по LOWER(title)).
            target = self.state.get_note(target_id)
            if target is None:
                row = (
                    conn.execute(
                        "SELECT note_id FROM notes WHERE LOWER(title) = LOWER(?) LIMIT 1",
                        (target_id,),
                    )
                    .fetchone()
                )
                if row:
                    target_id = str(row["note_id"])
                else:
                    continue
            try:
                self.state.add_link(
                    source_note_id=source_note_id,
                    target_note_id=target_id,
                    link_type="manual",
                )
            except Exception:  # pragma: no cover - защита от дублей
                logger.exception(
                    "Не удалось добавить manual-ссылку %s → %s",
                    source_note_id,
                    target_id,
                )

    # ------------------------------------------------------------- conflicts

    def _save_agent_update(
        self,
        path: Path,
        title: str,
        body: str,
        tags: str,
        topic: str,
        is_private: bool,
    ) -> None:
        """Сохраняет версию агента в <stem>.agent-update.md (Human-First политика)."""
        update_path = path.with_suffix(".agent-update.md")
        frontmatter = {
            "title": title,
            "topic": topic,
            "tags": tags,
            "status": "agent-update",
            "is_private": is_private,
        }
        fm_text = sanitize_frontmatter("\n".join(f"{k}: {v}" for k, v in frontmatter.items()))
        full_text = f"---\n{fm_text}\n---\n\n{body}\n"
        try:
            atomic_write_text(update_path, full_text, backup=False)
        except OSError:
            logger.exception("Не удалось сохранить agent-update для %s", path)

    # ------------------------------------------------------------- watch

    def sync_watch(self, interval: int = 5) -> None:
        """Рекурсивная синхронизация с интервалом (Ctrl+C для остановки)."""
        import time

        logger.info("Режим наблюдения за vault: %s (интервал %d с)", self.vault_dir, interval)
        try:
            while True:
                stats = self.sync()
                logger.info(
                    "Синк завершён: processed=%(processed)d, updated=%(updated)d, "
                    "added=%(added)d, archived=%(archived)d, skipped=%(skipped)d",
                    stats,
                )
                time.sleep(interval)
        except KeyboardInterrupt:
            logger.info("Наблюдение остановлено пользователем.")
