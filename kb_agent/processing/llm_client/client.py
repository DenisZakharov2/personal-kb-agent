"""Класс LLMClient: инициализация и композиция mixin'ов (v0.8.0)."""

from __future__ import annotations

import os
import sys
import threading
from typing import cast

from kb_agent.config import AppConfig
from kb_agent.processing.llm_client.judge import LLMJudgeMixin
from kb_agent.processing.llm_client.ollama import _probe_local_ollama_model
from kb_agent.processing.llm_client.policy import LLMPolicyMixin
from kb_agent.processing.llm_client.summarize import LLMSummarizeMixin
from kb_agent.processing.llm_client.transport import LLMTransportMixin
from kb_agent.processing.privacy import Redactor, is_local_provider
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.llm_client")


def _probe_for_init() -> tuple[str | None, str | None]:
    """Вызывает пробу Ollama, уважая переопределение на пакете-фасаде.

    До декомпозиции тесты/интеграции могли подменить
    ``kb_agent.processing.llm_client._probe_local_ollama_model``; сохраняем
    эту возможность, сначала проверяя символ на пакете.
    """
    package = sys.modules.get("kb_agent.processing.llm_client")
    probe = getattr(package, "_probe_local_ollama_model", None) if package is not None else None
    if callable(probe):
        return cast(tuple[str | None, str | None], probe())
    return _probe_local_ollama_model()


class LLMClient(
    LLMJudgeMixin,
    LLMPolicyMixin,
    LLMTransportMixin,
    LLMSummarizeMixin,
):
    """Клиент к любому OpenAI-совместимому API (композиция mixin'ов)."""

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.api_key = config.openai_api_key
        self.model = config.openai_model
        self.temperature = config.openai_temperature
        self.max_tokens = config.openai_max_tokens
        self.base_url = config.openai_base_url.rstrip("/")
        self.provider = config.llm_provider
        self.timeout = float(getattr(config, "llm_timeout", 60.0))
        self.max_retries = max(0, int(getattr(config, "llm_max_retries", 2)))
        # Circuit breaker: после N подряд неудачных запросов к LLM дальнейшие
        # вызовы блокируются без сетевого запроса, чтобы не тратить квоту/деньги
        # при постоянных ошибках провайдера (429, 5xx, сетевые сбои).
        self.circuit_failures = 0
        self.max_circuit_failures = max(1, int(getattr(config, "llm_max_circuit_failures", 5)))
        self.circuit_reset_after = float(getattr(config, "llm_circuit_reset_after", 300.0))
        self.circuit_opened_at: float | None = None
        self.circuit_open = False
        self._circuit_lock = threading.Lock()
        # Ответ последнего вызова complete(): нужна для записи generation_log
        # (токены, задержка, модель) без изменения сигнатуры методов.
        self.last_response = None
        self._http_client = None

        # Политика приватности (6.2).
        self.llm_judge_enabled = bool(getattr(config, "llm_judge_enabled", False))
        self.local_processing_mode = bool(getattr(config, "local_processing_mode", False))
        self.redactor = Redactor.from_config(config)
        self.is_local = is_local_provider(self.provider, self.base_url)
        self.auto_ollama_active = False

        # Local-only by default (P3): без API-ключа пробуем локальный Ollama;
        # отключается KB_DISABLE_AUTO_OLLAMA=1. Локальные провайдеры ключа не требуют.
        if not self.api_key and self.provider not in ("ollama", "local", "custom"):
            if os.environ.get("KB_DISABLE_AUTO_OLLAMA", "").strip().lower() not in (
                "1",
                "true",
                "yes",
            ):
                local_model, local_base_url = _probe_for_init()
                if local_model and local_base_url:
                    logger.info(
                        "API ключ не задан: переключаюсь на локальный Ollama (модель %s)",
                        local_model,
                    )
                    self.provider = "ollama"
                    self.base_url = local_base_url + "/v1"
                    self.model = local_model
                    self.is_local = True
                    self.auto_ollama_active = True
                else:
                    logger.warning("API ключ LLM не задан (KB_OPENAI_API_KEY)")
            else:
                logger.warning("API ключ LLM не задан (KB_OPENAI_API_KEY)")

        if self.local_processing_mode and not self.is_local:
            logger.error(
                "Режим локальной обработки включён, но провайдер '%s' не является "
                "локальным — запросы к внешнему LLM будут заблокированы.",
                self.provider,
            )
