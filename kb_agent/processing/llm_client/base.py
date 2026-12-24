"""Базовый класс mixin'ов LLMClient (v0.8.0)."""

from __future__ import annotations

import threading

import httpx

from kb_agent.config import AppConfig
from kb_agent.processing.llm_client.models import LLMResponse
from kb_agent.processing.privacy import Redactor


class LLMClientBase:
    """Общие атрибуты LLMClient и заглушки межсекционных методов для mypy."""

    # Значения по умолчанию на уровне класса: позволяют использовать объект,
    # созданный без __init__ (например, заглушки в тестах).
    is_local: bool = False
    local_processing_mode: bool = False
    redactor: Redactor = Redactor()
    llm_judge_enabled: bool = False
    _in_judge_call: bool = False

    config: AppConfig
    api_key: str | None
    model: str
    temperature: float
    max_tokens: int
    base_url: str
    provider: str
    timeout: float
    max_retries: int
    circuit_failures: int
    max_circuit_failures: int
    circuit_reset_after: float
    circuit_opened_at: float | None
    circuit_open: bool
    _circuit_lock: threading.Lock
    last_response: LLMResponse | None
    _http_client: httpx.Client | None

    # Заглушки, переопределяемые mixin'ами.
    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        raise NotImplementedError

    def privacy_policy_error(self) -> str | None:
        raise NotImplementedError

    def is_source_excluded(self, source_id: str | None) -> bool:
        raise NotImplementedError

    def _prepare_messages(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        raise NotImplementedError

    def _llm_judge_allows(self, text: str) -> bool:
        raise NotImplementedError

    def _is_in_judge_call(self) -> bool:
        return bool(getattr(self, "_in_judge_call", False))

    def _circuit_remaining(self, now: float) -> float | None:
        raise NotImplementedError

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError
