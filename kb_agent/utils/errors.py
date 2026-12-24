"""Единый контракт ошибок для MCP и CLI (v0.7.6).

Контракт содержит четыре поля:
- ``error_code`` — машиночитаемый код ошибки;
- ``message`` — человекочитаемое описание;
- ``retryable`` — можно ли безопасно повторить операцию;
- ``hint`` — что сделать, чтобы исправить ситуацию или обойти ошибку.

MCP сохраняет legacy-поле ``code`` (равное ``error_code``) для обратной
совместимости с существующими клиентами. CLI в JSON-выводе сохраняет
legacy-поле ``error`` (текст сообщения).
"""

from __future__ import annotations

from typing import Any, Final

DEFAULT_ERROR_HINT: Final[str] = "Check the input data and retry the operation."

# Коды, для которых повтор операции может помочь без изменения запроса.
RETRYABLE_ERROR_CODES: Final[frozenset[str]] = frozenset(
    {
        "rate_limited",
        "internal_error",
        "extraction_error",
        "timeout",
        "network_error",
    }
)

ERROR_HINTS: Final[dict[str, str]] = {
    "rate_limited": "Wait and retry later; reduce the call frequency.",
    "unknown_tool": "Check the tool name against the available tools list.",
    "invalid_argument": "Check the arguments against the tool input schema.",
    "validation_error": "Check argument types and required fields.",
    "not_found": "Check the identifier: the requested object does not exist.",
    "forbidden": "The operation is denied by security or privacy policy.",
    "extraction_error": "The URL content could not be extracted; check the page and retry.",
    "internal_error": "Retry the request; if the error persists, check kb-agent logs.",
    "config_error": "Check .env / KB_* environment variables and file paths.",
    "unavailable": "Install the required dependency or configure a provider/LLM first.",
    "conflict": "The object changed or already exists; reload the current state and retry.",
    "invalid_state": "The object is in a state that does not allow this operation.",
    "io_error": "Check file paths, permissions and free disk space.",
    "timeout": "The request timed out; retry or increase the timeout setting.",
    "network_error": "Check network connectivity and endpoint availability, then retry.",
}


def is_retryable(error_code: str) -> bool:
    """Возвращает True, если ошибку с данным кодом имеет смысл повторить."""
    return error_code in RETRYABLE_ERROR_CODES


def error_hint(error_code: str) -> str:
    """Возвращает подсказку по умолчанию для кода ошибки."""
    return ERROR_HINTS.get(error_code, DEFAULT_ERROR_HINT)


def error_contract(
    error_code: str,
    message: str,
    *,
    retryable: bool | None = None,
    hint: str | None = None,
) -> dict[str, Any]:
    """Собирает канонические поля контракта ошибки.

    ``retryable`` и ``hint`` можно переопределить явно, если конкретный
    вызов знает больше о своей ошибке, чем код по умолчанию.
    """
    return {
        "error_code": error_code,
        "message": message,
        "retryable": is_retryable(error_code) if retryable is None else bool(retryable),
        "hint": error_hint(error_code) if hint is None else hint,
    }
