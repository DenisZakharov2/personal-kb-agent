"""Формирование дайджестов конвейера (v0.8.0)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from kb_agent.processing.pipeline.base import PipelineBase
from kb_agent.storage.vault import atomic_write_text
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.pipeline")


class PipelineDigestMixin(PipelineBase):
    """Дайджест запуска в vault и scheduled-дайджест."""

    def _write_vault_digest(
        self,
        processing: dict,
        tg_stats: dict,
        yt_stats: dict,
    ) -> Path:
        """Записывает Дайджест.md в vault после запуска конвейера."""
        digest_path = self.vault.vault_path / "Дайджест.md"

        lines: list[str] = []
        lines.append("# Дайджест запуска конвейера")
        lines.append("")
        lines.append(f"Дата: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC")
        lines.append("")

        lines.append("## Сбор из источников")
        lines.append(
            f"- Telegram: новых {tg_stats['new']}, спама {tg_stats['spam']}, "
            f"уже было {tg_stats['existing']}"
        )
        lines.append(
            f"- YouTube: новых {yt_stats['new']}, пропущено {yt_stats['skipped']}, "
            f"с субтитрами {yt_stats['with_subtitles']}"
        )
        lines.append("")

        lines.append("## Обработка очереди")
        lines.append(f"- Всего обработано: {processing['processed']}")
        lines.append(f"- Создано заметок: {processing['created']}")
        lines.append(f"- Обновлено заметок: {processing.get('updated', 0)}")
        relevance_skipped = processing.get("relevance_skipped", 0)
        other_skipped = processing["skipped"] - relevance_skipped
        lines.append(f"- Пропущено (relevance): {relevance_skipped}")
        lines.append(f"- Пропущено (другое): {max(0, other_skipped)}")
        lines.append(f"- Ошибок: {processing['failed']}")
        lines.append("")

        atomic_write_text(digest_path, "\n".join(lines), backup=True)
        return digest_path

    def _maybe_build_scheduled_digest(self) -> str | None:
        """Формирует scheduled-дайджест в конце ``process run``, если он включён.

        Условия: ``KB_DIGEST_ENABLED=true`` и в таблице ``digests`` ещё нет
        дайджеста заданного периода (``KB_DIGEST_SCHEDULE``: daily/weekly/all,
        по умолчанию daily), созданного сегодня (UTC). Возвращает путь к
        файлу дайджеста или None. Любые ошибки (невалидный период, БД, LLM,
        vault) только логируются: дайджест не должен ронять конвейер.
        """
        if not getattr(self.config, "digest_enabled", False):
            return None
        period = str(getattr(self.config, "digest_schedule", "daily") or "daily").strip().lower()
        if period not in ("daily", "weekly", "all"):
            logger.warning(
                "KB_DIGEST_SCHEDULE=%r не поддерживается (ожидается daily/weekly/all) — "
                "scheduled-дайджест пропущен",
                period,
            )
            return None
        try:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if self.state.has_digest_created_on(today, period=period):
                logger.info("Scheduled-дайджест (%s) за %s уже существует — пропуск", period, today)
                return None
            from kb_agent.core.digest import build_digest

            path = build_digest(self.state, self.llm, self.config, period=period, output="vault")
            if path:
                logger.info("Сформирован scheduled-дайджест (%s): %s", period, path)
            return path
        except Exception as exc:  # noqa: BLE001
            logger.warning("Scheduled-дайджест (%s) не сформирован: %s", period, exc)
            return None
