"""Единый кэш тяжёлых сервисов процесса (RuntimeServices, v0.7.6).

``EmbeddingEngine`` и ``Reranker`` загружают ML-модели, а ``LLMClient`` и
remote-``EmbeddingEngine`` держат постоянные ``httpx.Client`` (keep-alive/TLS).
Создание таких объектов на каждый вызов MCP, CLI или поискового запроса
дорого, поэтому ``RuntimeServices`` кэширует экземпляры по отпечатку
релевантных настроек конфигурации и потокобезопасно заменяет их при изменении
конфига, закрывая старые HTTP-клиенты.

Модуль намеренно импортирует тяжёлые классы лениво внутри методов, чтобы:
- избежать циклов импорта (``mcp.runtime -> core.runtime_services -> ...``);
- уважать monkeypatch тестов на уровне модулей (``kb_agent.core.embeddings``).
"""

from __future__ import annotations

import os
import threading
from typing import TYPE_CHECKING, Any

from kb_agent.config import AppConfig
from kb_agent.utils.logger import setup_logger

if TYPE_CHECKING:
    from kb_agent.core.embeddings import EmbeddingEngine
    from kb_agent.core.reranker import Reranker
    from kb_agent.processing.llm_client import LLMClient

logger = setup_logger("kb_agent.core.runtime_services")


def _llm_key(config: AppConfig) -> tuple[object, ...]:
    """Отпечаток настроек, влияющих на поведение ``LLMClient``."""
    return (
        config.llm.provider,
        config.llm.api_key,
        config.llm.base_url,
        config.llm.model,
        config.llm.temperature,
        config.llm.max_tokens,
        float(config.llm.timeout),
        int(config.llm.max_retries),
        int(getattr(config, "llm_max_circuit_failures", 5)),
        float(getattr(config, "llm_circuit_reset_after", 300.0)),
        bool(config.privacy.llm_judge_enabled),
        bool(config.privacy.local_processing_mode),
        config.privacy.redact_fields,
        config.privacy.redact_sources,
        os.environ.get("KB_DISABLE_AUTO_OLLAMA", ""),
    )


def _embedding_key(
    config: AppConfig,
    model_name: str | None,
    device: str | None,
    provider: str | None,
) -> tuple[object, ...]:
    """Отпечаток настроек, влияющих на поведение ``EmbeddingEngine``."""
    return (
        provider,
        model_name,
        device,
        config.embedding.provider,
        config.embedding.model,
        config.embedding.base_url,
        config.embedding.api_key,
        config.llm.base_url,
        config.llm.api_key,
        bool(config.privacy.local_processing_mode),
    )


def _reranker_key(config: AppConfig, model_name: str | None) -> tuple[object, ...]:
    """Отпечаток настроек, влияющих на поведение ``Reranker``."""
    return (model_name, str(config.embedding.reranker_model or ""))


def _close_quietly(resource: Any) -> None:
    if resource is None:
        return
    close = getattr(resource, "close", None)
    if close is None:
        return
    try:
        close()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Не удалось закрыть ресурс %s: %s", type(resource).__name__, exc)


class RuntimeServices:
    """Потокобезопасный кэш сервисов уровня процесса.

    Один экземпляр на процесс (``runtime_services``) переиспользуется MCP,
    ``SearchEngine``, ``Pipeline`` и CLI. При изменении релевантных настроек
    старый экземпляр закрывается, а новый создаётся лениво.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._llm: LLMClient | None = None
        self._llm_cache_key: tuple[object, ...] | None = None
        self._embedding_engine: EmbeddingEngine | None = None
        self._embedding_cache_key: tuple[object, ...] | None = None
        self._reranker: Reranker | None = None
        self._reranker_cache_key: tuple[object, ...] | None = None

    def get_llm_client(self, config: AppConfig) -> LLMClient:
        """Возвращает кэшированный ``LLMClient`` для настроек ``config``."""
        from kb_agent.processing.llm_client import LLMClient

        key = _llm_key(config)
        with self._lock:
            if self._llm is not None and self._llm_cache_key == key:
                return self._llm
            client = LLMClient(config)
            old = self._llm
            self._llm = client
            self._llm_cache_key = key
        _close_quietly(old)
        return client

    def get_embedding_engine(
        self,
        config: AppConfig,
        *,
        model_name: str | None = None,
        device: str | None = None,
        provider: str | None = None,
    ) -> EmbeddingEngine:
        """Возвращает кэшированный ``EmbeddingEngine`` для настроек ``config``."""
        from kb_agent.core.embeddings import EmbeddingEngine

        key = _embedding_key(config, model_name, device, provider)
        with self._lock:
            if self._embedding_engine is not None and self._embedding_cache_key == key:
                return self._embedding_engine
            engine = EmbeddingEngine(
                model_name=model_name,
                device=device,
                config=config,
                provider=provider,
            )
            old = self._embedding_engine
            self._embedding_engine = engine
            self._embedding_cache_key = key
        _close_quietly(old)
        return engine

    def get_reranker(
        self,
        config: AppConfig,
        *,
        model_name: str | None = None,
    ) -> Reranker:
        """Возвращает кэшированный ``Reranker`` для настроек ``config``."""
        from kb_agent.core.reranker import Reranker

        key = _reranker_key(config, model_name)
        with self._lock:
            if self._reranker is not None and self._reranker_cache_key == key:
                return self._reranker
            reranker = Reranker(model_name=model_name, config=config)
            self._reranker = reranker
            self._reranker_cache_key = key
            return reranker

    def close(self) -> None:
        """Закрывает кэшированные HTTP-клиенты и очищает кэш (идемпотентно)."""
        with self._lock:
            llm = self._llm
            embedding = self._embedding_engine
            self._llm = None
            self._llm_cache_key = None
            self._embedding_engine = None
            self._embedding_cache_key = None
            self._reranker = None
            self._reranker_cache_key = None
        _close_quietly(llm)
        _close_quietly(embedding)
        try:
            from kb_agent.core import reranker as _reranker_mod

            cache = getattr(_reranker_mod, "_MODEL_CACHE", None)
            if isinstance(cache, dict):
                cache.clear()
        except Exception:
            logger.warning("Не удалось очистить кэш _MODEL_CACHE reranker", exc_info=True)


# Глобальный кэш уровня процесса.
runtime_services = RuntimeServices()
