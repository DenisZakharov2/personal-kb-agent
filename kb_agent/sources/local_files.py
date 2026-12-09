"""Сборщик локальных файлов (P1).

Сканирует указанную директорию на файлы .md/.txt/.markdown и пишет их
содержимое в raw_queue. Использует хеш содержимого для дедупликации.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.sources.local_files")

SUPPORTED_EXTENSIONS = {".md", ".markdown", ".txt"}


def collect_local_files_source(
    state: StateManager,
    source_id: str,
    watch_dir: str,
    limit: int,
) -> dict:
    """Собирает файлы из локальной директории и пишет в raw_queue.

    watch_dir — путь к директории для сканирования.
    limit — максимум новых файлов за запуск.
    """
    root = Path(watch_dir).expanduser().resolve()
    if not root.is_dir():
        logger.error("Директория не найдена: %s", root)
        return {"source": "local_files", "new": 0, "skipped": 0, "error": "директория не найдена"}

    files = sorted(
        p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    if limit and limit > 0:
        files = files[:limit]

    new_count = 0
    skipped_count = 0

    for fpath in files:
        try:
            text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            logger.warning("Не удалось прочитать %s: %s", fpath, exc)
            skipped_count += 1
            continue

        external_id = str(fpath)
        title = fpath.stem
        canonical_url = f"file://{fpath}"
        raw_hash = hashlib.sha256((title + text).encode("utf-8")).hexdigest()

        if state.is_processed(external_id):
            skipped_count += 1
            continue

        queue_id = state.enqueue(
            source_id=source_id,
            external_id=external_id,
            canonical_url=canonical_url,
            title=title,
            raw_text=text,
            raw_hash=raw_hash,
            published_at=None,
        )
        if queue_id is None:
            skipped_count += 1
            continue
        new_count += 1

    logger.info(
        "Локальные файлы (%s): найдено=%s, новых=%s, пропущено=%s",
        root,
        len(files),
        new_count,
        skipped_count,
    )

    return {
        "source": "local_files",
        "new": new_count,
        "skipped": skipped_count,
    }
