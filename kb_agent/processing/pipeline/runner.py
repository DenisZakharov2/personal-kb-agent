"""Оркестрация запуска конвейера и текстовый дайджест запуска (v0.8.0)."""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timezone
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.prompts import ensure_prompt_seeded
from kb_agent.core.relevance import RelevanceGate
from kb_agent.core.runtime_services import runtime_services
from kb_agent.processing.pipeline.base import (
    PipelineBase,
    tg_stats_empty,
    yt_stats_empty,
)
from kb_agent.sources.manager import run_collection
from kb_agent.sources.registry import SourceRegistry, ensure_sources_file
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.pipeline")


def _resolve_patchable(name: str, default: Any) -> Any:
    """Разрешает символ на пакете-фасаде (совместимость monkeypatch тестов)."""
    package = sys.modules.get("kb_agent.processing.pipeline")
    if package is not None:
        candidate = getattr(package, name, default)
        if candidate is not None:
            return candidate
    return default


def run_pipeline(pipeline: PipelineBase) -> dict:
    """Запускает полный конвейер: сбор + обработка (экс-Pipeline.run)."""
    logger.info("=== Запуск конвейера наполнения ===")
    pipeline.state.init_db()

    # Политика приватности (6.2): если включён локальный режим, а провайдер
    # внешний — конвейер не запускается и ничего не отправляет наружу.
    policy_error = pipeline.llm.privacy_policy_error()
    if policy_error:
        logger.error("%s", policy_error)
        return {
            "collection": {
                "telegram": tg_stats_empty(),
                "youtube": yt_stats_empty(),
                "errors": [policy_error],
            },
            "health": {},
            "summary": {"total_sources": 0, "healthy": 0, "failed": 0, "skipped": 0},
            "processing": {
                "processed": 0,
                "created": 0,
                "updated": 0,
                "skipped": 0,
                "relevance_skipped": 0,
                "failed": 0,
            },
            "catalog": "",
            "vault_digest": "",
            "scheduled_digest": "",
            "ok": False,
        }

    # Создаём файл источников, если его нет (R-05).
    ensure_sources_file_fn = _resolve_patchable("ensure_sources_file", ensure_sources_file)
    sources_path = ensure_sources_file_fn(config=pipeline.config)
    sources_text = sources_path.read_text(encoding="utf-8") if sources_path.exists() else ""
    if not any(line.strip().startswith("- ") for line in sources_text.splitlines()):
        logger.warning(
            "Реестр источников пуст (%s). Добавьте источники: kb-agent sources add ...",
            sources_path,
        )
    # Однократный импорт источников из YAML в SQLite при пустой таблице
    # (на чистой установке или в CI). Это делается только здесь в Pipeline.run(),
    # а не в SourceRegistry.load(), чтобы не переимпортировать после удаления источников.
    registry_cls = _resolve_patchable("SourceRegistry", SourceRegistry)
    registry = registry_cls(sources_path=sources_path, state=pipeline.state)
    try:
        registry.load()
        if not registry.list() and sources_path.exists():
            imported = registry.import_from_yaml(sources_path)
            if imported:
                logger.info("Выполнен начальный импорт %s источников из %s", imported, sources_path)
    except sqlite3.OperationalError as exc:
        # Таблица sources может не существовать, если init_db был замокнут (тесты)
        logger.debug("Пропуск импорта источников: %s", exc)
    # Импортируем базовую версию системного промпта в prompt_history,
    # чтобы работали откат промпта и self-improve.
    seed_prompt_fn = _resolve_patchable("ensure_prompt_seeded", ensure_prompt_seeded)
    seed_prompt_fn(pipeline.config, pipeline.state)

    # Загружаем профиль и настраиваем Relevance Gate (+embedding-boost P4:
    # движок создаётся лениво, модель грузится только при реальном embed).
    profile = pipeline._load_profile()
    try:
        embedding_engine = runtime_services.get_embedding_engine(pipeline.config)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Relevance Gate без embeddings: %s", exc)
        embedding_engine = None
    pipeline._embedding_engine = embedding_engine
    relevance_cls = _resolve_patchable("RelevanceGate", RelevanceGate)
    pipeline.relevance = relevance_cls(profile, embedding_engine=embedding_engine)
    logger.info("Профиль загружен: темы=%s", list(pipeline.relevance.topics))

    # Шаг 1: Сбор из всех активных источников в raw_queue
    run_collection_fn = _resolve_patchable("run_collection", run_collection)
    collection = run_collection_fn(config=pipeline.config, state=pipeline.state)
    tg_stats = {"new": 0, "spam": 0, "existing": 0}
    yt_stats = {"new": 0, "skipped": 0, "with_subtitles": 0}
    # Сводка по всем 7 типам источников (P2-05).
    source_type_stats: dict[str, dict] = {}
    TYPE_PREFIXES = (
        ("tg_", "telegram"),
        ("yt_", "youtube"),
        ("rss_", "rss"),
        ("web_", "web"),
        ("x_", "x"),
        ("gmail_", "gmail"),
        ("local_", "local_files"),
    )
    for sid, stats in collection.by_source.items():
        source_type = stats.get("source_type")
        if not source_type:
            for prefix, tname in TYPE_PREFIXES:
                if sid.startswith(prefix):
                    source_type = tname
                    break
        if not source_type:
            source_type = sid
        st = source_type_stats.setdefault(
            source_type, {"new": 0, "skipped": 0, "failed": 0, "existing": 0}
        )
        st["new"] += stats.get("new", 0)
        st["skipped"] += stats.get("skipped", 0)
        st["failed"] += stats.get("failed", 0)
        st["existing"] += stats.get("existing", 0)
        if sid.startswith("tg_"):
            tg_stats["new"] += stats.get("new", 0)
            tg_stats["spam"] += stats.get("spam", 0)
            tg_stats["existing"] += stats.get("skipped", stats.get("existing", 0))
        elif sid.startswith("yt_"):
            yt_stats["new"] += stats.get("new", 0)
            yt_stats["skipped"] += stats.get("skipped", 0)
            yt_stats["with_subtitles"] += stats.get("with_subtitles", 0)

    # Шаг 2: Обработка очереди (с Relevance Gate)
    digest = pipeline._process_queue()

    # Шаг 3: Генерация Каталог.md
    catalog_path = pipeline.catalog.generate()
    logger.info("Каталог обновлён: %s", catalog_path)

    # Шаг 4: Запись Дайджест.md в vault
    digest_path = pipeline._write_vault_digest(digest, tg_stats, yt_stats)
    logger.info("Дайджест записан: %s", digest_path)

    # Плановая очистка истёкших фактов памяти агента (P4).
    try:
        removed_memories = pipeline.state.cleanup_expired_memories()
        if removed_memories:
            logger.info("Удалено истёкших фактов памяти: %s", removed_memories)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Очистка истёкших фактов памяти пропущена: %s", exc)

    # Авто-суммаризация сессий агента с накопившимися фактами (P4-optional).
    try:
        from kb_agent.core.memory import MemoryEngine

        min_new = int(getattr(pipeline.config, "session_summary_min_messages", 20) or 0)
        if min_new > 0:
            memory_engine = MemoryEngine(pipeline.state, llm=pipeline.llm)
            for session in pipeline.state.list_sessions():
                if memory_engine.summarize_session_if_needed(
                    str(session["session_id"]), min_new_messages=min_new
                ):
                    logger.info("Авто-суммаризация сессии %s выполнена", session["session_id"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Авто-суммаризация сессий пропущена: %s", exc)

    # Проактивные авто-инсайты (v0.7.0): ошибки не переводят process run в exit code 1.
    proactive_created = 0
    try:
        if getattr(pipeline.config, "proactive_insights_enabled", True):
            from kb_agent.core.proactive_insights import ProactiveInsightEngine

            p_settings = pipeline.state.proactive.get_settings()
            if p_settings["enabled"] and p_settings["preset"] != "off":
                p_engine = ProactiveInsightEngine(
                    pipeline.config,
                    pipeline.state,
                    pipeline.llm,
                    embedding_engine=embedding_engine,
                )
                p_report = p_engine.scan()
                proactive_created = len(p_report.created_insights)
                if proactive_created:
                    logger.info("Сформировано проактивных авто-инсайтов: %s", proactive_created)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Сканирование проактивных авто-инсайтов пропущено: %s", exc)

    # Scheduled-дайджест (KB_DIGEST_ENABLED): в конце запуска, если за
    # сегодня дайджеста ещё нет. Ошибки дайджеста не роняют конвейер.
    scheduled_digest_path = pipeline._maybe_build_scheduled_digest()

    collection_errors = list(collection.errors or [])
    processing_failed = digest.get("failed", 0)
    ok = not collection_errors and processing_failed == 0 and not digest.get("breaker_open", False)

    # P2-14: Health summary — статус каждого источника (ok/failed/skipped).
    error_by_source: dict[str, str] = {}
    for err in collection_errors:
        if ": " in err:
            source_id, text = err.split(": ", 1)
            error_by_source[source_id] = text
        else:
            error_by_source[err] = err

    health: dict[str, dict] = {}
    for source_id, stats in collection.by_source.items():
        if source_id in collection.skipped:
            # Выключенный источник не собирался — статус skipped.
            continue
        error = error_by_source.get(source_id)
        if error:
            health[source_id] = {
                "status": "failed",
                "new": 0,
                "skipped": 0,
                "failed": 1,
                "error": error,
            }
        else:
            health[source_id] = {
                "status": "ok",
                "new": stats.get("new", 0),
                "skipped": stats.get("skipped", 0),
                "failed": 0,
                "error": None,
            }
    for source_id, reason in collection.skipped.items():
        health[source_id] = {
            "status": "skipped",
            "new": 0,
            "skipped": 1,
            "failed": 0,
            "error": reason,
        }

    summary = {
        "total_sources": len(health),
        "healthy": sum(1 for h in health.values() if h["status"] == "ok"),
        "failed": sum(1 for h in health.values() if h["status"] == "failed"),
        "skipped": sum(1 for h in health.values() if h["status"] == "skipped"),
    }

    # Итоговый дайджест (P2-14: ошибки сбора/обработки попадают в итог,
    # флаг ok определяет политику exit code в CLI).
    result = {
        "collection": {
            "telegram": tg_stats,
            "youtube": yt_stats,
            "by_type": source_type_stats,
            "errors": collection_errors,
        },
        "health": health,
        "summary": summary,
        "processing": digest,
        "catalog": str(catalog_path),
        "vault_digest": str(digest_path),
        "scheduled_digest": scheduled_digest_path or "",
        "proactive_insights_created": proactive_created,
        "ok": ok,
    }
    logger.info("=== Конвейер завершён (ok=%s, sources=%s) ===", ok, summary)
    return result


def format_run_digest(result: dict) -> str:
    """Текстовый дайджест результата запуска для CLI."""
    lines: list[str] = []
    lines.append("# Дайджест запуска конвейера")
    lines.append("")
    lines.append(f"Дата: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC")
    lines.append("")

    coll = result["collection"]
    tg = coll["telegram"]
    yt = coll["youtube"]
    lines.append("## Сбор из источников")
    lines.append(f"- Telegram: новых {tg['new']}, спама {tg['spam']}, уже было {tg['existing']}")
    lines.append(
        f"- YouTube: новых {yt['new']}, пропущено {yt['skipped']}, с субтитрами {yt['with_subtitles']}"
    )
    lines.append("")

    proc = result["processing"]
    lines.append("## Обработка очереди")
    lines.append(f"- Всего обработано: {proc['processed']}")
    lines.append(f"- Создано заметок: {proc['created']}")
    relevance_skipped = proc.get("relevance_skipped", 0)
    lines.append(f"- Пропущено (relevance): {relevance_skipped}")
    lines.append(f"- Пропущено (другое): {max(0, proc['skipped'] - relevance_skipped)}")
    lines.append(f"- Ошибок: {proc['failed']}")
    lines.append("")

    return "\n".join(lines)


def run_digest_impl(config: AppConfig, pipeline_cls: type[PipelineBase]) -> str:
    """Создаёт Pipeline, запускает его и возвращает текстовый дайджест."""
    pipeline = pipeline_cls(config)
    try:
        result = pipeline.run()
    finally:
        pipeline.close()
    return format_run_digest(result)
