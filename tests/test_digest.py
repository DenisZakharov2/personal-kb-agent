"""Тесты дайджеста и MOC (P1-A)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from kb_agent.config import AppConfig
from kb_agent.core.digest import build_digest, build_moc
from kb_agent.processing.llm_client import LLMClient, LLMResponse
from kb_agent.storage.state import StateManager


def _make_config(temp_dir: Path) -> AppConfig:
    return AppConfig(
        vault_path=temp_dir / "vault",
        data_dir=temp_dir / "data",
        db_path=temp_dir / "data" / "state.db",
        sources_path=temp_dir / "data" / "sources.yaml",
        profile_path=temp_dir / "data" / "user_profile.yaml",
        log_path=temp_dir / "data" / "kb_agent.log",
        prompts_dir=temp_dir / "config" / "prompts",
        llm_provider="ollama",
        openai_api_key=None,
        openai_model="test-model",
        openai_temperature=0.0,
        openai_max_tokens=1000,
        telegram_channels="",
        youtube_channels="",
        yt_months=1,
        yt_sub_langs="ru,en",
        limit=10,
    )


def _add_note(
    state: StateManager,
    note_id: str,
    title: str,
    content: str,
    topic: str = "Общее",
    tags: str = "",
    days_ago: int = 0,
    source_id: str | None = None,
) -> None:
    """Добавляет заметку в БД с заданной датой создания."""
    created = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    conn = state.connect()
    conn.execute(
        """
        INSERT INTO notes (note_id, title, topic, tags, source_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (note_id, title, topic, tags, source_id, created, created),
    )
    conn.execute(
        """
        INSERT INTO notes_fts (note_id, title, tags, topic, content)
        VALUES (?, ?, ?, ?, ?)
        """,
        (note_id, title, tags, topic, content),
    )
    conn.commit()


class TestListNotesByPeriod:
    def test_returns_notes_without_date_filter(self, state):
        _add_note(state, "n1", "Заметка 1", "содержимое 1", days_ago=0)
        _add_note(state, "n2", "Заметка 2", "содержимое 2", days_ago=5)
        notes = state.list_notes_by_period()
        assert len(notes) == 2

    def test_filters_by_date_from(self, state):
        _add_note(state, "n1", "Сегодня", "содержимое", days_ago=0)
        _add_note(state, "n2", "Неделю назад", "содержимое", days_ago=10)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        notes = state.list_notes_by_period(date_from=today)
        assert len(notes) == 1
        assert notes[0]["note_id"] == "n1"

    def test_filters_by_date_to(self, state):
        _add_note(state, "n1", "Сегодня", "содержимое", days_ago=0)
        _add_note(state, "n2", "Неделю назад", "содержимое", days_ago=10)
        yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        notes = state.list_notes_by_period(date_to=yesterday)
        assert len(notes) == 1
        assert notes[0]["note_id"] == "n2"

    def test_excludes_archived_by_default(self, state):
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO notes (note_id, title, topic, tags, created_at, updated_at, is_archived)
            VALUES ('arch', 'Архивная', 'Общее', '', ?, ?, 1)
            """,
            (
                datetime.now(timezone.utc).isoformat(),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.execute(
            """
            INSERT INTO notes_fts (note_id, title, tags, topic, content)
            VALUES ('arch', 'Архивная', '', 'Общее', 'содержимое')
            """
        )
        conn.commit()
        notes = state.list_notes_by_period()
        assert all(n["note_id"] != "arch" for n in notes)


class TestBuildDigest:
    def test_creates_digest_file(self, temp_dir, config, state, monkeypatch):
        _add_note(state, "n1", "Тестовая заметка", "Содержимое о тестировании", days_ago=0)

        def fake_complete(self, messages, *, model=None, temperature=None, max_tokens=None):
            return LLMResponse(
                text="# Дайджест\n\nСегодня было одно событие.\n\n- [[n1]] Тестовая заметка",
                model=model,
                prompt_tokens=10,
                completion_tokens=20,
                latency_ms=5.0,
                error=None,
            )

        monkeypatch.setattr(LLMClient, "complete", fake_complete)

        path = build_digest(state, LLMClient(config), config, period="daily")
        assert Path(path).exists()
        content = Path(path).read_text(encoding="utf-8")
        assert "Тестовая заметка" in content

    def test_handles_empty_notes(self, temp_dir, config, state, monkeypatch):
        def fake_complete(self, messages, *, model=None, temperature=None, max_tokens=None):
            return LLMResponse(
                text="# Дайджест\n\nЗаметок нет.",
                model=model,
                prompt_tokens=5,
                completion_tokens=10,
                latency_ms=3.0,
                error=None,
            )

        monkeypatch.setattr(LLMClient, "complete", fake_complete)

        path = build_digest(state, LLMClient(config), config, period="daily")
        assert Path(path).exists()
        content = Path(path).read_text(encoding="utf-8")
        assert "Заметок нет" in content

    def test_handles_llm_error(self, temp_dir, config, state, monkeypatch):
        _add_note(state, "n1", "Заметка", "содержимое", days_ago=0)

        def fake_complete(self, messages, *, model=None, temperature=None, max_tokens=None):
            return LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="API недоступен",
            )

        monkeypatch.setattr(LLMClient, "complete", fake_complete)

        path = build_digest(state, LLMClient(config), config, period="daily")
        assert Path(path).exists()
        content = Path(path).read_text(encoding="utf-8")
        # P4: при недоступном LLM — детерминированный fallback со списком заметок.
        assert "[[n1]]" in content
        assert "Ошибка формирования дайджеста" not in content


class TestBuildMoc:
    def test_creates_moc_file(self, temp_dir, config, state, monkeypatch):
        _add_note(
            state, "n1", "Заметка о Python", "Изучаем Python", topic="Программирование", days_ago=0
        )
        _add_note(state, "n2", "Заметка о готовке", "Рецепт борща", topic="Кулинария", days_ago=1)

        def fake_complete(self, messages, *, model=None, temperature=None, max_tokens=None):
            return LLMResponse(
                text="# Карта контента\n\n## Программирование\n- [[n1]] Заметка о Python\n\n## Кулинария\n- [[n2]] Заметка о готовке",
                model=model,
                prompt_tokens=10,
                completion_tokens=20,
                latency_ms=5.0,
                error=None,
            )

        monkeypatch.setattr(LLMClient, "complete", fake_complete)

        path = build_moc(state, LLMClient(config), config)
        assert Path(path).exists()
        content = Path(path).read_text(encoding="utf-8")
        assert "Карта контента" in content
        assert "Заметка о Python" in content
        assert "Заметка о готовке" in content

    def test_handles_llm_error(self, temp_dir, config, state, monkeypatch):
        _add_note(state, "n1", "Заметка", "содержимое", days_ago=0)

        def fake_complete(self, messages, *, model=None, temperature=None, max_tokens=None):
            return LLMResponse(
                text="",
                model=model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error="API недоступен",
            )

        monkeypatch.setattr(LLMClient, "complete", fake_complete)

        path = build_moc(state, LLMClient(config), config)
        assert Path(path).exists()
        content = Path(path).read_text(encoding="utf-8")
        # P4: при недоступном LLM — детерминированный fallback со списком заметок.
        assert "[[n1]]" in content
        assert "Ошибка формирования MOC" not in content
