"""Сборщик локальных файлов (P1).

Сканирует указанную директорию на файлы .md/.txt/.markdown/.pdf/.docx и пишет их
содержимое в raw_queue. Использует хеш содержимого для дедупликации.

Пропускает служебные директории (.obsidian, .git, node_modules, .venv и т.д.)
и скрытые файлы (начинающиеся с точки).
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import fitz  # type: ignore[import-untyped]  # PyMuPDF — нет типов, используем как есть
from docx import Document as DocxDocument

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.sources.local_files")

SUPPORTED_EXTENSIONS = {".md", ".markdown", ".txt", ".pdf", ".docx"}

# Директории, которые всегда пропускаются при сканировании.
IGNORED_DIRS = {
    ".obsidian",
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "Архив",
    ".trash",
}

# Файлы, которые всегда пропускаются.
IGNORED_FILES = {".DS_Store", "Thumbs.db"}


def _is_ignored(path: Path, root: Path) -> bool:
    """Проверяет, находится ли путь в игнорируемой директории или файле."""
    # Пропускаем скрытые файлы и директории (начинаются с точки), кроме самой корневой.
    for part in path.relative_to(root).parts:
        if part.startswith(".") and part not in (".", ".."):
            return True
        if part in IGNORED_DIRS:
            return True
    return path.name in IGNORED_FILES


MAX_PDF_PAGES = 200
MAX_DOCX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024  # 100 MB защита от zip-bomb


def _validate_docx_archive(fpath: Path) -> None:
    import zipfile

    with zipfile.ZipFile(fpath, "r") as zf:
        total_uncompressed = sum(info.file_size for info in zf.infolist())
    if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
        raise ValueError(
            f"DOCX архив превышает лимит распакованного размера "
            f"({total_uncompressed} > {MAX_DOCX_UNCOMPRESSED_BYTES} байт)"
        )


def _extract_text(fpath: Path) -> str:
    """Извлекает текст из файла в зависимости от расширения."""
    suffix = fpath.suffix.lower()
    if suffix in (".md", ".markdown", ".txt"):
        return fpath.read_text(encoding="utf-8", errors="replace")
    if suffix == ".pdf":
        doc = fitz.open(str(fpath))
        try:
            pages = []
            for idx, page in enumerate(doc):
                if idx >= MAX_PDF_PAGES:
                    logger.warning("PDF %s обрезан по лимиту %d страниц", fpath, MAX_PDF_PAGES)
                    break
                pages.append(page.get_text())
            return "\n".join(pages)
        finally:
            doc.close()
    if suffix == ".docx":
        _validate_docx_archive(fpath)
        doc = DocxDocument(str(fpath))
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    # Пользовательские расширения (extensions в конфиге источника) читаем как текст.
    return fpath.read_text(encoding="utf-8", errors="replace")


def collect_local_files_source(
    state: StateManager,
    source_id: str,
    watch_dir: str,
    limit: int,
    *,
    extensions: set[str] | None = None,
) -> dict:
    """Собирает файлы из локальной директории и пишет в raw_queue.

    watch_dir — путь к директории для сканирования.
    limit — максимум новых файлов за запуск.
    extensions — свои расширения (напр. {".md", ".rst"}); по умолчанию SUPPORTED_EXTENSIONS.
    Изменившиеся файлы (тот же путь, другой хеш) переимпортируются обновлением
    существующего элемента очереди.
    """
    root = Path(watch_dir).expanduser().resolve()
    if not root.is_dir():
        logger.error("Директория не найдена: %s", root)
        return {"source": "local_files", "new": 0, "skipped": 0, "error": "директория не найдена"}

    supported = (
        {("." + e.lstrip(".").lower()) for e in extensions} if extensions else SUPPORTED_EXTENSIONS
    )
    max_file_bytes = 20 * 1024 * 1024  # 20 MB лимит защиты от OOM / zip-bomb
    files: list[Path] = []
    for candidate in sorted(root.rglob("*")):
        if candidate.is_symlink():
            logger.warning(
                "Пропущен симлинк (защита от выхода за пределы watch_dir): %s", candidate
            )
            continue
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_relative_to(root):
            logger.warning("Пропущен файл вне watch_dir: %s", candidate)
            continue
        if (
            resolved.is_file()
            and resolved.suffix.lower() in supported
            and not _is_ignored(resolved, root)
        ):
            files.append(resolved)

    new_count = 0
    skipped_count = 0

    for fpath in files:
        if limit and limit > 0 and new_count >= limit:
            break
        try:
            if fpath.stat().st_size > max_file_bytes:
                logger.warning(
                    "Пропущен слишком большой файл (>%d МБ): %s",
                    max_file_bytes // (1024 * 1024),
                    fpath,
                )
                skipped_count += 1
                continue
            text = _extract_text(fpath)
        except OSError as exc:
            logger.warning("Не удалось прочитать %s: %s", fpath, exc)
            skipped_count += 1
            continue
        except Exception as exc:  # noqa: BLE001
            logger.warning("Ошибка извлечения текста из %s: %s", fpath, exc)
            skipped_count += 1
            continue

        external_id = str(fpath)
        title = fpath.stem
        canonical_url = f"file://{fpath}"
        raw_hash = hashlib.sha256((title + text).encode("utf-8")).hexdigest()

        existing = state.get_queue_item_by_external(source_id, external_id)
        if existing is not None:
            if existing.get("raw_hash") == raw_hash:
                skipped_count += 1
                continue
            # Файл изменился: обновляем элемент очереди и возвращаем в обработку.
            try:
                updated = state.update_queue_item_content(
                    source_id,
                    external_id,
                    title=title,
                    raw_text=text,
                    raw_hash=raw_hash,
                    published_at=None,
                )
            except Exception as exc:  # noqa: BLE001 (напр. коллизия raw_hash)
                logger.warning("Не удалось обновить %s: %s", fpath, exc)
                skipped_count += 1
                continue
            if updated:
                new_count += 1
            else:
                skipped_count += 1
            continue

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


def watch_local_files_source(
    state: StateManager,
    source_id: str,
    watch_dir: str,
    interval: int = 60,
    limit: int = 50,
    *,
    extensions: set[str] | None = None,
    max_iterations: int | None = None,
) -> int:
    """Режим наблюдения: сканирует директорию каждые `interval` секунд.

    Работает до прерывания (Ctrl+C) или max_iterations сканов (для тестов/CLI --once).
    Подходит для запуска как отдельного фонового процесса или через systemd/timer.
    Возвращает число выполненных сканирований.
    """
    root = Path(watch_dir).expanduser().resolve()
    if not root.is_dir():
        logger.error("Директория не найдена: %s", root)
        return 0

    logger.info("Режим наблюдения за %s (интервал %s с)", root, interval)
    iterations = 0
    try:
        while True:
            collect_local_files_source(state, source_id, watch_dir, limit, extensions=extensions)
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("Наблюдение остановлено пользователем.")
    return iterations
