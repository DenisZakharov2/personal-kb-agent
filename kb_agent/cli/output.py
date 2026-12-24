"""Общий вывод CLI в формате JSON (Этап 4)."""

from __future__ import annotations

import json
from typing import Any, NoReturn

import typer

from kb_agent.utils.errors import error_contract


def output_json(data: dict[str, Any]) -> None:
    """Печатает данные в формате JSON (UTF-8, отступ 2)."""
    typer.echo(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def error_payload(
    error_code: str,
    message: str,
    *,
    retryable: bool | None = None,
    hint: str | None = None,
    legacy_error: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Собирает JSON-конверт ошибки CLI с единым контрактом.

    Сохраняет legacy-поле ``error`` (по умолчанию равно ``message``), чтобы
    не ломать существующих потребителей JSON-вывода CLI.
    """
    payload: dict[str, Any] = error_contract(error_code, message, retryable=retryable, hint=hint)
    payload["error"] = message if legacy_error is None else legacy_error
    payload.update(extra)
    return payload


def output_error(
    error_code: str,
    message: str,
    *,
    json_output: bool = False,
    retryable: bool | None = None,
    hint: str | None = None,
    legacy_error: str | None = None,
    exit_code: int = 1,
    err: bool = True,
    **extra: Any,
) -> NoReturn:
    """Печатает ошибку (JSON или текст) и завершает команду с кодом выхода."""
    if json_output:
        output_json(
            error_payload(
                error_code,
                message,
                retryable=retryable,
                hint=hint,
                legacy_error=legacy_error,
                **extra,
            )
        )
    else:
        typer.echo(message, err=err)
    raise typer.Exit(code=exit_code)
