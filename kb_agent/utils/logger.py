"""Логирование приложения (Этап 1).

Используется только стандартная библиотека logging (без loguru).
Чувствительные данные скрываются в логах. Поддерживается ротация файлового
журнала (P2-08).
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
from datetime import datetime, timezone
from pathlib import Path

_SECRET_PATTERNS = [
    (re.compile(r"(sk-(?:proj|ant|or-v1|or)-[A-Za-z0-9_-]{16,})"), "sk-***"),
    (re.compile(r"(sk-[A-Za-z0-9_-]{20,})"), "sk-***"),
    (re.compile(r"(AKIA[0-9A-Z]{16})"), "aws-***"),
    (re.compile(r"(AIza[0-9A-Za-z_-]{35})"), "gcp-***"),
    (re.compile(r"(eyJ[A-Za-z0-9_-]{20,})"), "jwt-***"),
    (
        re.compile(
            r"(password|passwd|pwd|secret|token|api_key|apikey)\s*[:=]\s*(\S+)",
            re.IGNORECASE,
        ),
        r"\1=***",
    ),
]

_LOGGER_FORMAT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
# Ротация: до 5 МБ на файл, хранить до 5 файлов.
_LOG_MAX_BYTES = 5 * 1024 * 1024
_LOG_BACKUP_COUNT = 5


_SECRET_PATTERNS.extend(
    [
        (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE), r"\1***"),
        (
            re.compile(r"([?&](?:api_key|key|token|access_token)=)[^&\s]+", re.IGNORECASE),
            r"\1***",
        ),
    ]
)


def mask_secrets(text: str) -> str:
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_secrets(record.msg)
        if isinstance(record.args, dict):
            record.args = {
                k: mask_secrets(v) if isinstance(v, str) else v for k, v in record.args.items()
            }
        elif isinstance(record.args, tuple):
            # Маскируем только строки, чтобы не ломать %d/%f форматирование числовых аргументов.
            record.args = tuple(mask_secrets(a) if isinstance(a, str) else a for a in record.args)
        if record.exc_text:
            record.exc_text = mask_secrets(record.exc_text)
        return True


def _has_console_handler(logger: logging.Logger) -> bool:
    return any(
        isinstance(h, logging.StreamHandler)
        and not isinstance(h, logging.handlers.RotatingFileHandler)
        for h in logger.handlers
    )


def _has_file_handler(logger: logging.Logger, path: Path) -> bool:
    resolved = path.resolve()
    return any(
        isinstance(h, logging.handlers.RotatingFileHandler)
        and Path(h.baseFilename).resolve() == resolved
        for h in logger.handlers
    )


class SafeTextFormatter(logging.Formatter):
    """Текстовый форматтер, маскирующий секреты в traceback (exc_info)."""

    def formatException(self, ei: object) -> str:
        return mask_secrets(super().formatException(ei))  # type: ignore[arg-type]


class JsonFormatter(logging.Formatter):
    """Структурированный JSON-лог: одна запись — один JSON-объект (P4)."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": mask_secrets(record.getMessage()),
        }
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc_info"] = mask_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


def _make_formatter() -> logging.Formatter:
    if os.environ.get("KB_LOG_JSON", "").strip().lower() in ("1", "true", "yes"):
        return JsonFormatter()
    return SafeTextFormatter(_LOGGER_FORMAT)


def setup_logger(
    name: str = "kb_agent",
    log_path: Path | None = None,
    level: int = logging.INFO,
) -> logging.Logger:
    """Создаёт/настраивает логгер с консолью и, по желанию, rotating файлом.

    Вызывается повторно безопасно: консольный и файловый обработчики
    добавляются по одному разу.
    """
    logger = logging.getLogger(name)
    logger.setLevel(level)
    logger.propagate = False

    fmt = _make_formatter()

    if not _has_console_handler(logger):
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(fmt)
        console_handler.addFilter(SecretFilter())
        logger.addHandler(console_handler)

    if log_path is not None:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not _has_file_handler(logger, log_path):
            file_handler = logging.handlers.RotatingFileHandler(
                log_path,
                maxBytes=_LOG_MAX_BYTES,
                backupCount=_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
            file_handler.setFormatter(fmt)
            file_handler.addFilter(SecretFilter())
            logger.addHandler(file_handler)
    return logger


def configure_file_logging(log_path: Path | None = None, level: int = logging.INFO) -> None:
    """Подключает rotating файловый журнал ко всем существующим логгерам kb_agent.

    Вызывается после загрузки конфигурации (когда известен config.log_file).
    Модульные логгеры (создаются при импорте) уже имеют консольный обработчик;
    здесь добавляется общий файловый обработчик.
    """
    if log_path is None:
        return
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    names = {"kb_agent"} | {
        name
        for name in logging.root.manager.loggerDict
        if name == "kb_agent" or name.startswith("kb_agent.")
    }
    for name in names:
        setup_logger(name, log_path=log_path, level=level)
