"""Дайджест и MOC (Map of Content) для базы знаний (P1-A).

Формирует markdown-дайджест за период и общую карту заметок, сохняя их
в vault/Digests/YYYY-MM-DD.md и vault/MOC.md соответственно.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from kb_agent.config import AppConfig
from kb_agent.processing.llm_client import LLMClient
from kb_agent.storage.state import StateManager
from kb_agent.storage.vault import atomic_write_text
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.digest")

DIGEST_SYSTEM_PROMPT = """Вы — опытный редактор базы знаний. Ваша задача — составить дайджест
заметок за указанный период.

Требования:
1. Отвечайте ТОЛЬКО на русском языке.
2. Начните с краткого введения (2-3 предложения) о том, что было за период.
3. Сгруппируйте заметки по темам (поле «Тема» каждой заметки).
4. Для каждой темы дайте краткое резюме (2-4 предложения) и список заметок
   с их заголовками и ID в формате `- [[note_id]] Заголовок`.
5. В конце укажите общую статистику: сколько заметок, из каких источников.
6. Не придумывайте фактов, которых нет в заметках.
7. Если заметок нет — честно укажите это."""

MOC_SYSTEM_PROMPT = """Вы — опытный редактор базы знаний. Ваша задача — составить карту контента (MOC)
для всей базы знаний.

Требования:
1. Отвечайте ТОЛЬКО на русском языке.
2. Начните с краткого введения о назначении базы знаний.
3. Сгруппируйте все заметки по темам (поле «Тема»).
4. Для каждой темы дайте краткое описание и список заметок в формате
   `- [[note_id]] Заголовок`.
5. В конце укажите общую статистику: количество заметок, темы, источники.
6. Не придумывайте фактов."""


def _period_dates(period: str) -> tuple[str | None, str | None]:
    """Возвращает (date_from, date_to) для заданного периода."""
    now = datetime.now(timezone.utc)
    if period == "daily":
        date_from = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        date_to = now.strftime("%Y-%m-%d")
        return date_from, date_to
    if period == "weekly":
        date_from = (now - timedelta(days=7)).strftime("%Y-%m-%d")
        date_to = now.strftime("%Y-%m-%d")
        return date_from, date_to
    if period == "all":
        return None, None
    raise ValueError(f"Неизвестный период: {period}. Ожидается daily/weekly/all.")


def _notes_to_markdown(notes: list[dict]) -> str:
    """Превращает список заметок в текст для подачи в LLM."""
    if not notes:
        return "Заметок за выбранный период нет."
    lines: list[str] = []
    for n in notes:
        lines.append(
            f"• ID: {n['note_id']} | Тема: {n.get('topic') or '—'} | "
            f"Теги: {n.get('tags') or '—'} | Источник: {n.get('source_id') or '—'}"
        )
        content = n.get("content") or ""
        preview = content[:400].replace("\n", " ")
        lines.append(f"  Содержимое: {preview}...")
        lines.append("")
    return "\n".join(lines)


def _save_to_vault(vault_path: Path, subdir: str, filename: str, content: str) -> Path:
    """Сохраняет содержимое в vault/<subdir>/<filename>."""
    target_dir = vault_path / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = target_dir / filename
    atomic_write_text(target_path, content, backup=True)
    return target_path


def build_digest(
    state: StateManager,
    llm: LLMClient,
    config: AppConfig,
    period: str = "daily",
) -> str:
    """Формирует дайджест заметок за период и сохраняет в vault/Digests/.

    Возвращает путь к созданному файлу.
    """
    date_from, date_to = _period_dates(period)
    notes = state.list_notes_by_period(
        date_from=date_from,
        date_to=date_to,
        include_archived=False,
        include_private=True,
        limit=500,
    )

    notes_md = _notes_to_markdown(notes)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    user_prompt = f"""Период: {period} ({date_from or "все время"} — {date_to or "все время"}).
Всего заметок: {len(notes)}.

Заметки:
{notes_md}

Составьте дайджест согласно инструкции выше."""

    response = llm.complete(
        [
            {"role": "system", "content": DIGEST_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        model=config.openai_model,
        temperature=config.openai_temperature,
        max_tokens=config.openai_max_tokens,
    )

    if response.error:
        logger.warning("LLM ошибка при формировании дайджеста: %s", response.error)
        digest_text = f"""# Дайджест ({period}, {today})

Ошибка формирования дайджеста через LLM: {response.error}

Заметок найдено: {len(notes)}.
"""
    else:
        digest_text = response.text or ""

    vault_path = Path(config.vault_dir) if config.vault_dir else Path(config.data_dir) / "vault"
    target_path = _save_to_vault(vault_path, "Digests", f"{today}.md", digest_text)
    logger.info("Дайджест сохранён: %s", target_path)
    return str(target_path)


def build_moc(
    state: StateManager,
    llm: LLMClient,
    config: AppConfig,
) -> str:
    """Формирует карту контента (MOC) всех заметок и сохраняет в vault/MOC.md.

    Возвращает путь к созданному файлу.
    """
    notes = state.list_notes_by_period(
        include_archived=False,
        include_private=True,
        limit=1000,
    )

    notes_md = _notes_to_markdown(notes)

    user_prompt = f"""Всего заметок в базе: {len(notes)}.

Заметки:
{notes_md}

Составьте карту контента (MOC) согласно инструкции выше."""

    response = llm.complete(
        [
            {"role": "system", "content": MOC_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        model=config.openai_model,
        temperature=config.openai_temperature,
        max_tokens=config.openai_max_tokens,
    )

    if response.error:
        logger.warning("LLM ошибка при формировании MOC: %s", response.error)
        moc_text = f"""# Карта контента (MOC)

Ошибка формирования MOC через LLM: {response.error}

Заметок найдено: {len(notes)}.
"""
    else:
        moc_text = response.text or ""

    vault_path = Path(config.vault_dir) if config.vault_dir else Path(config.data_dir) / "vault"
    target_path = _save_to_vault(vault_path, "", "MOC.md", moc_text)
    logger.info("MOC сохранён: %s", target_path)
    return str(target_path)
