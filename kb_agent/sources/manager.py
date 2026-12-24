"""Менеджер опроса источников данных (Этап 5).

Берёт активные источники из SourceRegistry, опрашивает каждый через
соответствующий сборщик и пишет новые элементы в raw_queue SQLite.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from kb_agent.config import AppConfig, load_config
from kb_agent.sources.email import collect_email_source
from kb_agent.sources.local_files import collect_local_files_source
from kb_agent.sources.registry import (
    SourceConfig,
    SourceRegistry,
    discover_source_plugins,
)
from kb_agent.sources.rss import collect_rss_source
from kb_agent.sources.telegram import collect_telegram_source
from kb_agent.sources.web import collect_web_source
from kb_agent.sources.x import collect_x_source
from kb_agent.sources.youtube import collect_youtube_source
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.sources.manager")


@dataclass
class SourceCollectionResult:
    """Результат сбора из всех источников."""

    total_new: int = 0
    total_spam: int = 0
    total_skipped: int = 0
    total_with_subtitles: int = 0
    by_source: dict[str, dict] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    """Источники, которые не стали собираться: {source_id: причина} (например, выключен)."""


class SourceManager:
    """Опрашивает все активные источники и пишет в очередь."""

    def __init__(self, config: AppConfig, state: StateManager) -> None:
        self.config = config
        self.state = state
        # Источники берутся из канонического хранилища SQLite (SourceRegistry
        # с state). YAML (sources.yaml) — только экспорт/импорт, не источник
        # чтения для сборщика. На чистой установке реестр пуст; добавить
        # источник можно через `kb-agent sources add` или pending/MCP.
        registry_path = config.sources_file
        self.registry = SourceRegistry(sources_path=registry_path, state=state)

    def collect_all(self, limit: int | None = None) -> SourceCollectionResult:
        """Опрашивает все включённые источники."""
        limit = limit or self.config.limit
        self.registry.load()
        sources = self.registry.list(enabled_only=True)
        result = SourceCollectionResult()

        # Фиксируем выключенные источники для health summary (P2-14).
        for source in self.registry.list(enabled_only=False):
            if not source.enabled:
                result.skipped[source.id] = "источник выключен"

        if not sources:
            logger.warning(
                "Нет включённых источников в %s. Добавьте: "
                "kb-agent sources add telegram https://t.me/s/<канал>",
                self.registry.sources_path,
            )
            return result

        for source in sources:
            try:
                stats = self._collect_one(source, limit)
                result.by_source[source.id] = stats
                if stats.get("error"):
                    err_msg = str(stats["error"])
                    logger.error("Источник %s вернул ошибку сбора: %s", source.id, err_msg)
                    result.errors.append(f"{source.id}: {err_msg}")
                    self.registry.touch(source.id, checked=True, updated=False)
                    continue
                result.total_new += stats.get("new", 0)
                result.total_spam += stats.get("spam", 0)
                result.total_skipped += stats.get("skipped", stats.get("existing", 0))
                result.total_with_subtitles += stats.get("with_subtitles", 0)
                self.registry.touch(source.id, checked=True, updated=stats.get("new", 0) > 0)
            except Exception as exc:  # noqa: BLE001
                logger.error("Ошибка сбора из источника %s: %s", source.id, exc)
                result.errors.append(f"{source.id}: {exc}")
                result.by_source[source.id] = {"error": str(exc)}
                self.registry.touch(source.id, checked=True, updated=False)

        return result

    def collect_one(self, source_id: str, limit: int | None = None) -> dict:
        """Опрашивает один источник по id."""
        limit = limit or self.config.limit
        self.registry.load()
        source = self.registry.get(source_id)
        if not source:
            raise ValueError(f"Источник не найден: {source_id}")
        if not source.enabled:
            raise ValueError(f"Источник выключен: {source_id}")
        return self._collect_one(source, limit)

    def run_collection(self, limit: int | None = None) -> SourceCollectionResult:
        """Синоним ``collect_all`` для обратной совместимости с тестами."""
        return self.collect_all(limit=limit)

    def _collect_one(self, source: SourceConfig, limit: int) -> dict:
        """Опрашивает один источник в зависимости от типа."""
        if source.type == "telegram":
            return collect_telegram_source(
                self.state,
                source_id=source.id,
                channel=source.url,
                limit=limit,
            )
        if source.type == "youtube":
            return collect_youtube_source(
                self.state,
                source_id=source.id,
                channel_url=source.url,
                months=self.config.yt_months,
                sub_langs=self.config.yt_sub_langs,
                limit=limit,
            )
        if source.type == "rss":
            return collect_rss_source(
                self.state,
                source_id=source.id,
                feed_url=source.url,
                limit=limit,
            )
        if source.type == "local_files":
            extra_extensions = (
                source.extra.get("extensions") if isinstance(source.extra, dict) else None
            )
            extensions = (
                {str(e) for e in extra_extensions}
                if isinstance(extra_extensions, list) and extra_extensions
                else None
            )
            return collect_local_files_source(
                self.state,
                source_id=source.id,
                watch_dir=source.url,
                limit=limit,
                extensions=extensions,
            )
        if source.type == "web":
            return collect_web_source(
                self.state,
                source_id=source.id,
                url=source.url,
                limit=limit,
            )
        if source.type == "email":
            return collect_email_source(
                self.state,
                source_id=source.id,
                mailbox=source.url,
                limit=limit,
                config=self.config,
            )
        if source.type == "x":
            return collect_x_source(
                self.state,
                source_id=source.id,
                url=source.url,
                limit=limit,
            )
        collectors = discover_source_plugins()
        if source.type in collectors:
            return _call_plugin_collect(
                collectors[source.type], self.state, source.id, source.url, limit
            )
        raise ValueError(f"Неподдерживаемый тип источника: {source.type}")


def _call_plugin_collect(
    collect: Callable[..., dict], state: StateManager, source_id: str, url: str, limit: int
) -> dict:
    """Вызывает плагинный сборщик, передавая только параметры его сигнатуры."""
    import inspect

    available = {
        "state": state,
        "state_": state,
        "db": state,
        "source_id": source_id,
        "url": url,
        "channel": url,
        "feed_url": url,
        "watch_dir": url,
        "limit": limit,
    }
    try:
        params = inspect.signature(collect).parameters
    except (TypeError, ValueError):
        return collect(state, source_id=source_id, url=url, limit=limit)
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return collect(**available)
    kwargs = {name: available[name] for name in params if name in available}
    positional = [
        p
        for name, p in params.items()
        if name not in kwargs
        and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    args = [available[p.name] for p in positional if p.name in available]
    return collect(*args, **kwargs)


def run_collection(
    config: AppConfig | None = None, state: StateManager | None = None
) -> SourceCollectionResult:
    """Удобная точка входа для сбора из всех источников."""
    if config is None:
        config = load_config()
    if state is None:
        state = StateManager(config.db_file)
        state.init_db()
        created_here = True
    else:
        created_here = False
    try:
        manager = SourceManager(config, state)
        return manager.collect_all()
    finally:
        if created_here:
            state.close()
