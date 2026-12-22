"""Конфигурация приложения kb-agent (Этапы 1-2).

Чтение настроек из переменных окружения и файла .env (вручную, без python-dotenv).
Все пути и параметры валидируются через Pydantic v2.

Упакованные ресурсы (промпты, примеры конфигурации) читаются через
importlib.resources из пакета kb_agent.resources. Пользовательские данные
(vault, БД, профиль, источники) размещаются в data_dir.
"""

from __future__ import annotations

import os
from importlib import resources as importlib_resources
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator
from typing_extensions import Self

from kb_agent.utils.logger import configure_file_logging


def _get_project_root() -> Path | None:
    """Возвращает корень проекта если запущено из исходников (editable install), иначе None.

    Порядок поиска:
    1. Родительские директории текущего файла (``__file__``) — надёжный признак
       репозитория: не зависит от того, из какой папки запущен CLI.
    2. Текущая рабочая директория — только если она выглядит как корень этого
       проекта (есть ``pyproject.toml`` И каталог ``kb_agent``). Иначе случайный
       чужой ``pyproject.toml`` в CWD увёл бы пользовательские данные не туда.
    3. В установленном wheel ``pyproject.toml`` не найден — возвращаем None.
    """
    # 1. Поднимаемся вверх от расположения этого файла (режим разработки).
    here = Path(__file__).resolve()
    for parent in (here.parent, here.parent.parent, here.parent.parent.parent):
        if (parent / "pyproject.toml").exists() and (parent / "kb_agent").is_dir():
            return parent

    # 2. Fallback: CWD, но только если это действительно корень нашего проекта.
    cwd = Path.cwd()
    if (cwd / "pyproject.toml").exists() and (cwd / "kb_agent").is_dir():
        return cwd

    # 3. В wheel pyproject.toml не найден — возвращаем None
    return None


# Корень проекта (только для режима разработки / editable install).
# В wheel возвращает None.
PROJECT_ROOT = _get_project_root()

# Пакет с ресурсами (промпты, примеры конфигов), доставляемый с wheel
RESOURCES_PACKAGE = "kb_agent.resources"


# Базовая директория для пользовательских данных.
# Приоритет: KB_DATA_DIR env > PROJECT_ROOT/data (dev) > cwd/data (fallback).
def _default_data_dir() -> Path:
    if env_data_dir := os.environ.get("KB_DATA_DIR"):
        return Path(env_data_dir).expanduser().resolve()
    if PROJECT_ROOT is not None:
        return PROJECT_ROOT / "data"
    # Fallback: текущая рабочая директория / data
    return Path.cwd() / "data"


DEFAULT_DATA_DIR = _default_data_dir()

# Имена производных файлов под data_dir (используются, если поле не задано явно).
DEFAULT_DB_NAME = "state.db"
DEFAULT_SOURCES_NAME = "sources.yaml"
DEFAULT_PROFILE_NAME = "user_profile.yaml"
DEFAULT_LOG_NAME = "kb_agent.log"
DEFAULT_VAULT_SUBDIR = "vault"


def _read_env_file(path: Path) -> dict[str, str]:
    """Читает .env файл вручную (без библиотеки python-dotenv).

    Поддерживает:
    - Префикс `export ` в начале строки
    - Инлайн-комментарии после `#` (не внутри кавычек)
    - Значения в одинарных/двойных кавычках
    """
    env_vars: dict[str, str] = {}
    if not path.exists():
        return env_vars
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return env_vars
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw_line = lines[index]
        index += 1
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Убираем префикс export
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # Многострочное значение в двойных кавычках (python-dotenv-style):
        # незакрытая кавычка — добавляем следующие строки до закрывающей.
        if value.startswith('"') and value.count('"') % 2 == 1:
            while index < len(lines):
                value += "\n" + lines[index]
                index += 1
                if '"' in value.rsplit("\n", 1)[-1]:
                    break
        # Удаляем инлайн-комментарии (не внутри кавычек)
        in_single = False
        in_double = False
        for i, ch in enumerate(value):
            if ch == "'" and not in_double:
                in_single = not in_single
            elif ch == '"' and not in_single:
                in_double = not in_double
            elif ch == "#" and not in_single and not in_double:
                value = value[:i].rstrip()
                break
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
            value = value[1:-1]
        if key:
            env_vars[key] = value
    return env_vars


def read_resource_text(package: str, resource_name: str) -> str | None:
    """Читает содержимое упакованного ресурса в виде строки.

    Работает как с файлами на диске (режим разработки), так и с ресурсами
    внутри установленного wheel (importlib.resources).
    """
    try:
        return (
            importlib_resources.files(package).joinpath(resource_name).read_text(encoding="utf-8")
        )
    except (FileNotFoundError, ModuleNotFoundError, ImportError, TypeError, OSError):
        return None


class AppConfig(BaseModel):
    """Основная конфигурация приложения."""

    vault_path: Path | None = Field(
        default=None, description="Путь к Obsidian vault (по умолчанию data_dir/vault)"
    )
    data_dir: Path = Field(
        default_factory=_default_data_dir, description="Каталог данных приложения"
    )
    db_path: Path | None = Field(
        default=None, description="Путь к SQLite базе состояния (по умолчанию data_dir/state.db)"
    )
    sources_path: Path | None = Field(
        default=None, description="Путь к sources.yaml (по умолчанию data_dir/sources.yaml)"
    )
    profile_path: Path | None = Field(
        default=None,
        description="Путь к user_profile.yaml (по умолчанию data_dir/user_profile.yaml)",
    )
    log_path: Path | None = Field(
        default=None, description="Путь к лог-файлу (по умолчанию data_dir/kb_agent.log)"
    )
    prompts_dir: Path | None = Field(
        default=None, description="Каталог с пользовательскими промптами (опционально)"
    )
    templates_dir: Path | None = Field(
        default=None,
        description="Каталог шаблонов заметок по типам источников (по умолчанию config/templates)",
    )
    embedding_provider: str = Field(
        default="sentence-transformers",
        description="Провайдер embeddings: sentence-transformers (local), ollama, openai, custom",
    )
    embedding_model: str = Field(
        default="intfloat/multilingual-e5-small",
        description="Модель embeddings (для ollama/openai — модель endpoint /embeddings)",
    )
    embedding_base_url: str = Field(
        default="",
        description="Базовый URL embeddings endpoint (пусто — openai_base_url или дефолт провайдера)",
    )
    embedding_api_key: str = Field(
        default="",
        repr=False,
        description="API-ключ embeddings endpoint (пусто — openai_api_key)",
    )
    reranker_enabled: bool = Field(
        default=False,
        description="Включать ли cross-encoder rerank в гибридном поиске по умолчанию",
    )
    reranker_model: str = Field(
        default="BAAI/bge-reranker-v2-m3",
        description="Cross-encoder модель для rerank",
    )
    llm_judge_enabled: bool = Field(
        default=False,
        description="LLM-as-judge: вторая проверка сообщений с признаками prompt injection",
    )
    session_summary_min_messages: int = Field(
        default=20,
        description="Авто-суммаризация сессии после стольких новых фактов (0 — выключено)",
    )
    digest_enabled: bool = Field(
        default=False,
        description="Формировать дайджест в конце process run, если за сегодня его ещё нет",
    )
    digest_schedule: str = Field(
        default="daily",
        description="Период дайджеста по расписанию: daily / weekly / all",
    )
    proactive_insights_enabled: bool = Field(
        default=True,
        description="Глобальный рубильник проактивных авто-инсайтов (false отключает фичу)",
    )
    proactive_novelty_max_sim: float = Field(
        default=0.85,
        ge=0.5,
        le=0.99,
        description="Порог косинусного сходства для Novelty Gate проактивных инсайтов",
    )

    # LLM
    llm_provider: str = Field(
        default="openai",
        description="Провайдер: openai, kimi, anthropic, ollama, openrouter, custom",
    )
    openai_api_key: str | None = Field(
        default=None, repr=False, description="API-ключ LLM-провайдера"
    )
    openai_base_url: str = Field(
        default="https://api.openai.com/v1", description="Базовый URL API провайдера"
    )
    openai_model: str = Field(default="gpt-4o-mini", description="Модель LLM")
    openai_temperature: float = Field(default=0.3, description="Температура модели")
    openai_max_tokens: int = Field(default=2000, description="Максимум токенов в ответе")
    llm_timeout: float = Field(default=60.0, description="Таймаут запроса к LLM, секунд")
    llm_max_retries: int = Field(
        default=2,
        description="Число повторов запроса при 429/5xx и сетевых ошибках",
    )

    # Режим локальной обработки (6.2).
    # При local_processing_mode=True данные не уходят за пределы локального
    # Ollama/локальной модели. Внешние провайдеры (OpenAI, Kimi, OpenRouter)
    # блокируются.
    local_processing_mode: bool = Field(
        default=False,
        description="Режим локальной обработки: данные не отправляются внешнему LLM",
    )

    # Redaction (6.2): поля и источники, исключаемые из отправки внешнему LLM.
    redact_fields: str = Field(
        default="",
        description="Список полей для редакции через запятую (например, email,phone,canonical_url)",
    )
    redact_sources: str = Field(
        default="",
        description="Список source_id для редакции через запятую (исключаются из отправки внешнему LLM)",
    )

    # Параметры сбора (из .env / переменных окружения)
    telegram_channels: str = Field(
        default="",
        description="Каналы Telegram через запятую (используются при создании sources.yaml)",
    )
    telegram_bot_token: str = Field(
        default="",
        repr=False,
        description="Токен Telegram-бота для отправки дайджеста (--output telegram)",
    )
    telegram_chat_id: str = Field(
        default="",
        description="Chat ID получателя дайджеста в Telegram",
    )
    telegram_api_id: str = Field(
        default="",
        description="API ID Telethon (fallback сбора Telegram при блоке t.me)",
    )
    telegram_api_hash: str = Field(
        default="",
        repr=False,
        description="API hash Telethon (fallback сбора Telegram)",
    )
    email_imap_host: str = Field(
        default="", description="Хост IMAP для источника email (напр. imap.gmail.com)"
    )
    email_imap_user: str = Field(default="", description="Пользователь IMAP")
    email_imap_password: str = Field(
        default="", repr=False, description="Пароль IMAP (лучше app-password)"
    )
    youtube_channels: str = Field(
        default="",
        description="Каналы YouTube через запятую (используются при создании sources.yaml)",
    )
    yt_months: int = Field(default=16, description="Глубина бэклога YouTube в месяцах")
    yt_sub_langs: str = Field(default="ru,en", description="Языки субтитров через запятую")
    limit: int = Field(default=10, description="Постов/видео с каждого источника за запуск")

    @model_validator(mode="after")
    def _resolve_paths(self) -> Self:
        """Все пользовательские пути вычисляются от итогового data_dir.

        Относительные пути раскрываются относительно:
        - PROJECT_ROOT (если есть, режим разработки)
        - текущей рабочей директории (fallback для wheel)
        Зависимые пути (db, sources, profile, log, vault) по умолчанию размещаются под
        data_dir, если не заданы явно.
        """
        # Определяем базу для относительных путей
        path_base = PROJECT_ROOT if PROJECT_ROOT is not None else Path.cwd()

        # data_dir: относительный → path_base
        if not self.data_dir.is_absolute():
            self.data_dir = (path_base / self.data_dir).resolve()

        # vault_path: по умолчанию data_dir/vault
        if self.vault_path is None:
            self.vault_path = self.data_dir / DEFAULT_VAULT_SUBDIR
        elif not self.vault_path.is_absolute():
            self.vault_path = (path_base / self.vault_path).resolve()

        # Производные пути: по умолчанию под data_dir
        defaults = {
            "db_path": DEFAULT_DB_NAME,
            "sources_path": DEFAULT_SOURCES_NAME,
            "profile_path": DEFAULT_PROFILE_NAME,
            "log_path": DEFAULT_LOG_NAME,
        }
        for field_name, default_name in defaults.items():
            value = getattr(self, field_name)
            if value is None:
                setattr(self, field_name, self.data_dir / default_name)
            elif not value.is_absolute():
                setattr(self, field_name, (path_base / value).resolve())

        # prompts_dir: если задан и относительный → path_base
        if self.prompts_dir is not None and not self.prompts_dir.is_absolute():
            self.prompts_dir = (path_base / self.prompts_dir).resolve()

        # templates_dir: по умолчанию config/templates в корне проекта (dev),
        # относительный путь раскрывается относительно path_base.
        if self.templates_dir is None:
            default_templates = path_base / "config" / "templates"
            self.templates_dir = default_templates if default_templates.is_dir() else None
        elif not self.templates_dir.is_absolute():
            self.templates_dir = (path_base / self.templates_dir).resolve()

        return self

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # ---- Готовые пути (всегда определены после валидации) ----
    #
    # Валидатор _resolve_paths вычисляет все производные пути, поэтому для
    # потребителей удобны свойства без Optional — иначе каждый вызов
    # StateManager(...) упирался бы в «Path | None».

    @staticmethod
    def _require_path(value: Path | None, name: str) -> Path:
        """Возвращает путь или поднимает понятную ошибку конфигурации."""
        if value is None:
            raise ValueError(f"Путь '{name}' не определён в конфигурации")
        return value

    @property
    def db_file(self) -> Path:
        """Путь к файлу БД состояния (всегда определён)."""
        return self._require_path(self.db_path, "db_path")

    @property
    def profile_file(self) -> Path:
        """Путь к файлу профиля пользователя (всегда определён)."""
        return self._require_path(self.profile_path, "profile_path")

    @property
    def sources_file(self) -> Path:
        """Путь к файлу реестра источников (всегда определён)."""
        return self._require_path(self.sources_path, "sources_path")

    @property
    def log_file(self) -> Path:
        """Путь к файлу журнала (всегда определён)."""
        return self._require_path(self.log_path, "log_path")

    @property
    def vault_dir(self) -> Path:
        """Каталог Obsidian-vault (всегда определён)."""
        return self._require_path(self.vault_path, "vault_path")


def load_config(env_file: str | None = None) -> AppConfig:
    """Загружает конфигурацию.

    Приоритет: переменные окружения > явный env_file > стандартный .env > значения по умолчанию.

    Производные пути (db, sources, profile, log, vault) вычисляются
    относительно итогового data_dir, если не заданы явно.
    """
    env_vars: dict[str, str] = {}

    # 1. Сначала читаем стандартный .env (базовый слой)
    # Ищем .env в PROJECT_ROOT (dev) или в cwd (wheel)
    default_env_locations = []
    if PROJECT_ROOT is not None:
        default_env_locations.append(PROJECT_ROOT / ".env")
    default_env_locations.append(Path.cwd() / ".env")

    for env_path in default_env_locations:
        if env_path.exists():
            env_vars.update(_read_env_file(env_path))
            break  # читаем только первый найденный

    # 2. Затем читаем явный env_file, который перекрывает стандартный
    if env_file:
        env_vars.update(_read_env_file(Path(env_file)))

    # 3. Переменные окружения имеют наивысший приоритет
    env_mapping = {
        "KB_VAULT_PATH": "vault_path",
        "KB_DATA_DIR": "data_dir",
        "KB_DB_PATH": "db_path",
        "KB_SOURCES_PATH": "sources_path",
        "KB_PROFILE_PATH": "profile_path",
        "KB_LOG_PATH": "log_path",
        "KB_PROMPTS_DIR": "prompts_dir",
        "KB_TEMPLATES_DIR": "templates_dir",
        "KB_LLM_PROVIDER": "llm_provider",
        "KB_OPENAI_API_KEY": "openai_api_key",
        "KB_OPENAI_BASE_URL": "openai_base_url",
        "KB_OPENAI_MODEL": "openai_model",
        "KB_OPENAI_TEMPERATURE": "openai_temperature",
        "KB_OPENAI_MAX_TOKENS": "openai_max_tokens",
        "KB_LLM_TIMEOUT": "llm_timeout",
        "KB_LLM_MAX_RETRIES": "llm_max_retries",
        "KB_TELEGRAM_CHANNELS": "telegram_channels",
        "KB_TELEGRAM_BOT_TOKEN": "telegram_bot_token",
        "KB_TELEGRAM_CHAT_ID": "telegram_chat_id",
        "KB_TELEGRAM_API_ID": "telegram_api_id",
        "KB_TELEGRAM_API_HASH": "telegram_api_hash",
        "KB_EMAIL_IMAP_HOST": "email_imap_host",
        "KB_EMAIL_IMAP_USER": "email_imap_user",
        "KB_EMAIL_IMAP_PASSWORD": "email_imap_password",
        "KB_YOUTUBE_CHANNELS": "youtube_channels",
        "KB_YT_MONTHS": "yt_months",
        "KB_YT_SUB_LANGS": "yt_sub_langs",
        "KB_LIMIT": "limit",
        "KB_EMBEDDING_PROVIDER": "embedding_provider",
        "KB_EMBEDDING_MODEL": "embedding_model",
        "KB_EMBEDDING_BASE_URL": "embedding_base_url",
        "KB_EMBEDDING_API_KEY": "embedding_api_key",
        "KB_RERANKER_ENABLED": "reranker_enabled",
        "KB_RERANKER_MODEL": "reranker_model",
        "KB_LLM_JUDGE_ENABLED": "llm_judge_enabled",
        "KB_SESSION_SUMMARY_MIN_MESSAGES": "session_summary_min_messages",
        "KB_DIGEST_ENABLED": "digest_enabled",
        "KB_DIGEST_SCHEDULE": "digest_schedule",
        "KB_LOCAL_PROCESSING_MODE": "local_processing_mode",
        "KB_REDACT_FIELDS": "redact_fields",
        "KB_REDACT_SOURCES": "redact_sources",
        "KB_PROACTIVE_INSIGHTS_ENABLED": "proactive_insights_enabled",
        "KB_PROACTIVE_NOVELTY_MAX_SIM": "proactive_novelty_max_sim",
    }

    kwargs: dict[str, object] = {}
    for env_name, field_name in env_mapping.items():
        # Приоритет: переменная окружения > .env. Пустое значение (или одни
        # пробелы) считается «не задано» — иначе пустой секрет в CI подменял бы
        # значение по умолчанию пустой строкой (например, base_url без хоста).
        value = os.environ.get(env_name)
        if value is None:
            value = env_vars.get(env_name)
        if value is None or not value.strip():
            continue
        kwargs[field_name] = value

    config = AppConfig(**kwargs)  # type: ignore[arg-type]
    # Файловый журнал (rotating) по пути config.log_path, если задан.
    configure_file_logging(config.log_path)
    return config


def _safe_prompt_filename(prompt_name: str) -> str | None:
    """Отклоняет path traversal и разделители каталогов в имени промпта."""
    if not prompt_name or "/" in prompt_name or "\\" in prompt_name:
        return None
    if Path(prompt_name).name != prompt_name or prompt_name in (".", ".."):
        return None
    return prompt_name


def get_prompt_path(prompt_name: str) -> Path | None:
    """Возвращает путь к промпту в config/prompts (режим разработки).

    Для упакованных ресурсов (wheel) используйте get_prompt_text,
    который читает через importlib.resources.
    """
    safe_name = _safe_prompt_filename(prompt_name)
    if safe_name is None:
        return None
    # Fallback для разработки из исходников
    if PROJECT_ROOT is not None:
        base_dir = (PROJECT_ROOT / "config" / "prompts").resolve()
        fallback = (base_dir / safe_name).resolve()
        if fallback.is_relative_to(base_dir) and fallback.exists():
            return fallback
    return None


def get_prompt_text(prompt_name: str, config: AppConfig | None = None) -> str | None:
    """Читает содержимое промпта.

    Приоритет:
    1. Пользовательский файл в config.prompts_dir (если передан config)
    2. Упакованный ресурс kb_agent.resources (работает в установленном wheel)
    3. Файл в config/prompts (режим разработки из исходников)
    """
    safe_name = _safe_prompt_filename(prompt_name)
    if safe_name is None:
        return None
    # 1. Пользовательский файл из config.prompts_dir
    if config is not None and config.prompts_dir is not None:
        base_dir = config.prompts_dir.resolve()
        user_path = (base_dir / safe_name).resolve()
        if user_path.is_relative_to(base_dir) and user_path.exists():
            try:
                return user_path.read_text(encoding="utf-8")
            except OSError:
                pass

    # 2. Упакованный ресурс (wheel)
    text = read_resource_text(RESOURCES_PACKAGE, f"prompts/{prompt_name}")
    if text is not None:
        return text

    # 3. Fallback для разработки из исходников
    path = get_prompt_path(prompt_name)
    if path is not None:
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            return None
    return None
