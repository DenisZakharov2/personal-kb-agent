"""Универсальный клиент для работы с LLM-провайдерами (Этап 2, декомпозиция v0.8.0).

Работает с любым OpenAI-совместимым API: OpenAI, Kimi (Moonshot), OpenRouter,
Anthropic (через совместимый прокси), Ollama и др.

Пакет состоит из:
- ``models.py`` — ``SummaryData``, ``LLMResponse``, разбор JSON и нарезка текста;
- ``ollama.py`` — нормализация URL и проба локального Ollama;
- ``judge.py`` — LLM-as-judge (prompt-injection);
- ``policy.py`` — приватность, redaction, sanitization сообщений;
- ``transport.py`` — HTTP-транспорт, circuit breaker, retry, streaming;
- ``summarize.py`` — суммаризация и структурированный JSON;
- ``client.py`` — класс ``LLMClient``.

Публичные импорты ``from kb_agent.processing.llm_client import LLMClient``
сохранены. ``httpx`` реэкспортируется для patch-совместимости тестов
(``patch("kb_agent.processing.llm_client.httpx.Client")``).
"""

from __future__ import annotations

import httpx  # noqa: F401  (patch-совместимость: llm_client.httpx.Client)

from kb_agent.processing.llm_client.client import LLMClient
from kb_agent.processing.llm_client.models import (
    _SUMMARIZE_CHUNK_SIZE,
    SUMMARIZE_CHUNK_THRESHOLD,
    LLMResponse,
    SummaryData,
    _extract_json_block,
    _split_for_summarize,
)
from kb_agent.processing.llm_client.ollama import (
    _is_loopback_hostname,
    _normalize_ollama_base_url,
    _probe_local_ollama_model,
)
from kb_agent.processing.llm_client.transport import _RETRYABLE_STATUS

__all__ = [
    "SUMMARIZE_CHUNK_THRESHOLD",
    "_RETRYABLE_STATUS",
    "_SUMMARIZE_CHUNK_SIZE",
    "LLMClient",
    "LLMResponse",
    "SummaryData",
    "_extract_json_block",
    "_is_loopback_hostname",
    "_normalize_ollama_base_url",
    "_probe_local_ollama_model",
    "_split_for_summarize",
]
