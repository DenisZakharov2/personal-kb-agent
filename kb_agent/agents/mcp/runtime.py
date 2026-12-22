"""Кэш тяжёлых объектов MCP-сервера на уровне процесса (Трек B2).

Перенесено из ``kb_agent/agents/mcp_server.py`` (_Runtime, RateLimiter).
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kb_agent.core.reranker import Reranker

from kb_agent.config import AppConfig
from kb_agent.core.embeddings import EmbeddingEngine
from kb_agent.processing.llm_client import LLMClient
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.mcp.runtime")


class _Runtime:
    """Ленивый кэш конфигурации, StateManager и LLMClient на уровне процесса.

    Раньше на каждый вызов инструмента создавались StateManager и LLMClient,
    а state.close() не вызывался: соединения SQLite и WAL-файлы накапливались
    в течение сессии MCP-агента. Теперь объекты создаются лениво и переиспользуются,
    а закрываются явно при завершении сервера.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._config: AppConfig | None = None
        self._state: StateManager | None = None
        self._llm: LLMClient | None = None
        self._key: tuple | None = None
        self._embedding_engine: EmbeddingEngine | None = None
        self._reranker: Reranker | None = None
        self._executor: ThreadPoolExecutor | None = None

    @staticmethod
    def _config_key(config: AppConfig) -> tuple:
        return (
            str(config.db_file),
            config.llm_provider,
            config.openai_base_url,
            config.openai_model,
            bool(config.local_processing_mode),
            config.redact_fields,
            config.redact_sources,
        )

    def get(self) -> tuple[AppConfig, StateManager, LLMClient]:
        """Возвращает (config, state, llm), создавая их при первом обращении."""
        from kb_agent.agents.mcp_server import load_config

        config = load_config()
        key = self._config_key(config)
        with self._lock:
            if self._key != key:
                self._close_locked()
                state = StateManager(config.db_file)
                state.init_db()
                self._config = config
                self._state = state
                self._llm = LLMClient(config)
                self._key = key
            cached_config = self._config
            cached_state = self._state
            cached_llm = self._llm
        if cached_config is None or cached_state is None or cached_llm is None:
            raise RuntimeError("Не удалось инициализировать окружение MCP-сервера")
        return cached_config, cached_state, cached_llm

    def get_embedding_engine(self, config: AppConfig) -> EmbeddingEngine:
        """Кэширует EmbeddingEngine, чтобы не перезагружать веса PyTorch на каждый вызов."""
        with self._lock:
            if self._embedding_engine is None:
                self._embedding_engine = EmbeddingEngine(config=config)
            return self._embedding_engine

    def get_reranker(self, config: AppConfig) -> Reranker:
        """Кэширует cross-encoder Reranker."""
        from kb_agent.core.reranker import Reranker

        with self._lock:
            if self._reranker is None:
                self._reranker = Reranker(config=config)
            return self._reranker

    def get_executor(self) -> ThreadPoolExecutor:
        """Выделенный однопоточный executor для сериализации SQLite без блокировки event loop."""
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="kb-mcp-worker"
                )
            return self._executor

    def _close_locked(self) -> None:
        if self._state is not None:
            self._state.close()
        self._config = None
        self._state = None
        self._llm = None
        self._key = None
        self._embedding_engine = None
        self._reranker = None

    def close(self) -> None:
        """Закрывает соединение с БД и пул потоков (при завершении сервера)."""
        with self._lock:
            executor = self._executor
            self._executor = None
            self._close_locked()
        if executor is not None:
            executor.shutdown(wait=False)


class RateLimiter:
    """Простой token bucket на ключ (по умолчанию 30 вызовов в минуту).

    Используется в handle_call_tool перед выполнением любого инструмента.
    Не сохраняется между перезапусками сервера — только в сессии.
    """

    def __init__(self, max_calls: int = 30, period: float = 60.0) -> None:
        self.max_calls = max_calls
        self.period = period
        self.calls: dict[str, list[float]] = defaultdict(list)
        self._lock = threading.Lock()

    def allow(self, key: str = "default") -> bool:
        now = time.time()
        with self._lock:
            global_bucket = [t for t in self.calls["__global__"] if now - t < self.period]
            self.calls["__global__"] = global_bucket
            if len(global_bucket) >= self.max_calls * 2:
                return False
            bucket = [t for t in self.calls[key] if now - t < self.period]
            self.calls[key] = bucket
            if len(bucket) >= self.max_calls:
                return False
            bucket.append(now)
            global_bucket.append(now)
            return True


_runtime = _Runtime()
_limiter = RateLimiter()


def reset_runtime() -> None:
    """Сбрасывает кэш объектов MCP-сервера (используется в тестах)."""
    _runtime.close()


def run_in_executor(func: Any, *args: Any) -> Any:
    """Выполняет ``func`` в выделенном executor-потоке."""
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(_runtime.get_executor(), func, *args)
