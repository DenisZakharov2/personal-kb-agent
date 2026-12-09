"""Опциональная OpenTelemetry-трассировка (P4-optional).

Если extra `otel` не установлен, span — no-op контекст: код работает без
изменений. Установка: pip install '.[otel]' + OTEL_EXPORTER_OTLP_ENDPOINT.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

try:
    from opentelemetry import trace as _trace

    _TRACER: Any = _trace.get_tracer("kb_agent")
except Exception:  # noqa: BLE001 - OTel опционален
    _TRACER = None


@contextmanager
def llm_span(name: str, **attributes: Any) -> Iterator[None]:
    """Контекст спана LLM-вызова (no-op без установленного OTel)."""
    if _TRACER is None:
        yield
        return
    with _TRACER.start_as_current_span(name, attributes=attributes):
        yield
