"""Тесты полировки: авто-подсказки слияний, EN agent_prompt, kb_metrics, дайджест по расписанию."""

from __future__ import annotations

import json
from unittest.mock import patch

from kb_agent.core.relevance import RelevanceGate
from kb_agent.core.update import KnowledgeUpdater
from kb_agent.processing.llm_client import SummaryData
from kb_agent.processing.pipeline import Pipeline
from kb_agent.storage.pending import PendingManager


def _index_note(state, note_id, title, topic, content="текст", tags=""):
    state.index_note(
        note_id=note_id,
        title=title,
        tags=tags,
        topic=topic,
        content=content,
    )


class TestSuggestMergesForNote:
    """KnowledgeUpdater.suggest_merges_for_note: пары только с заданной заметкой."""

    def test_returns_pair_with_new_note_as_drop(self, config, state):
        _index_note(state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
        _index_note(state, "new1", "Купить квартиру выгодно", "Недвижимость", tags="жильё")
        _index_note(state, "other", "Про кошек", "Животные", tags="питомцы")

        suggestions = KnowledgeUpdater(config, state).suggest_merges_for_note("new1")

        assert len(suggestions) == 1
        suggestion = suggestions[0]
        # Существующая заметка — keep (note_id_1), новая — дубль (note_id_2).
        assert suggestion["note_id_1"] == "old1"
        assert suggestion["note_id_2"] == "new1"
        assert suggestion["similarity"] >= 0.5
        assert "общие теги" in suggestion["reason"]

    def test_missing_or_archived_note_returns_empty(self, config, state):
        _index_note(state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
        updater = KnowledgeUpdater(config, state)
        assert updater.suggest_merges_for_note("no-such-note") == []

        conn = state.connect()
        conn.execute("UPDATE notes SET is_archived = 1 WHERE note_id = 'old1'")
        conn.commit()
        _index_note(state, "new1", "Купить квартиру выгодно", "Недвижимость", tags="жильё")
        assert updater.suggest_merges_for_note("new1") == []

    def test_no_shared_tags_or_topic_no_suggestion(self, config, state):
        _index_note(state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
        _index_note(state, "new1", "Купить квартиру выгодно", "Другое", tags="прочее")
        assert KnowledgeUpdater(config, state).suggest_merges_for_note("new1") == []


class TestPipelineMergeSuggestions:
    """Pipeline._suggest_merge_pending: pending merge_notes без дублей."""

    def _make_pipeline(self, config):
        pipeline = Pipeline(config)
        pipeline.relevance = RelevanceGate({})
        return pipeline

    def test_creates_pending_once_and_dedupes(self, config):
        pipeline = self._make_pipeline(config)
        try:
            pipeline.state.init_db()
            _index_note(pipeline.state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
            _index_note(
                pipeline.state, "new1", "Купить квартиру выгодно", "Недвижимость", tags="жильё"
            )

            assert pipeline._suggest_merge_pending("new1") == 1
            # Повторный вызов не должен создавать дубль pending для той же пары.
            assert pipeline._suggest_merge_pending("new1") == 0

            pending_manager = PendingManager(pipeline.state, config)
            pending = pending_manager.list_changes(status="pending")
            merges = [c for c in pending if c["action"] == "merge_notes"]
            assert len(merges) == 1
            parameters = json.loads(merges[0]["parameters"])
            assert parameters == {"keep_note_id": "old1", "drop_note_id": "new1"}
            assert merges[0]["created_by"] == "pipeline:auto-merge-suggest"
        finally:
            pipeline.close()

    def test_existing_pending_reverse_order_dedupes(self, config):
        pipeline = self._make_pipeline(config)
        try:
            pipeline.state.init_db()
            _index_note(pipeline.state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
            _index_note(
                pipeline.state, "new1", "Купить квартиру выгодно", "Недвижимость", tags="жильё"
            )
            # Уже есть pending с обратным порядком keep/drop — пара та же.
            PendingManager(pipeline.state, config).create_change(
                action="merge_notes",
                entity_type="note",
                entity_id="old1",
                parameters={"keep_note_id": "new1", "drop_note_id": "old1"},
                created_by="test",
            )

            assert pipeline._suggest_merge_pending("new1") == 0
        finally:
            pipeline.close()

    def test_process_queue_creates_merge_suggestion(self, config):
        """После индексации новой похожей заметки появляется pending merge_notes."""
        pipeline = self._make_pipeline(config)
        try:
            pipeline.state.init_db()
            _index_note(pipeline.state, "old1", "Как купить квартиру", "Недвижимость", tags="жильё")
            pipeline.state.enqueue(
                source_id="tg_test",
                external_id="tg_merge1",
                canonical_url="https://t.me/s/chan/1",
                title="Купить квартиру выгодно",
                raw_text="текст поста про покупку квартиры",
                raw_hash="hash-merge1",
            )

            with patch.object(pipeline.llm, "summarize_structured") as mock_summarize:
                mock_summarize.return_value = SummaryData(
                    title="Купить квартиру выгодно",
                    content="## Суть\nКак купить квартиру выгодно.",
                    tags=["жильё"],
                    topic="Недвижимость",
                )
                digest = pipeline._process_queue()

            assert digest["created"] == 1
            assert digest["merge_suggestions"] == 1
            pending = PendingManager(pipeline.state, config).list_changes(status="pending")
            merges = [c for c in pending if c["action"] == "merge_notes"]
            assert len(merges) == 1
            parameters = json.loads(merges[0]["parameters"])
            assert parameters["keep_note_id"] == "old1"
            assert parameters["drop_note_id"] != "old1"
        finally:
            pipeline.close()


class TestAgentPromptEn:
    """agent_prompt_en: файл, сидинг и выбор для EN-вопросов в SearchEngine."""

    def test_en_file_synced_and_loadable(self, config):
        from kb_agent.config import PROJECT_ROOT, get_prompt_text

        text = get_prompt_text("agent_prompt_en.md", config)
        assert text and len(text) > 200
        assert "knowledge base assistant" in text
        assert "In English" in text

        assert PROJECT_ROOT is not None
        config_text = (PROJECT_ROOT / "config/prompts/agent_prompt_en.md").read_text(
            encoding="utf-8"
        )
        resource_text = (PROJECT_ROOT / "kb_agent/resources/prompts/agent_prompt_en.md").read_text(
            encoding="utf-8"
        )
        assert config_text == resource_text == text

    def test_seeded_as_active_prompt(self, config, state):
        from kb_agent.core.prompts import AGENT_PROMPT_EN_NAME, ensure_prompt_seeded

        ensure_prompt_seeded(config, state)
        row = state.get_active_prompt(AGENT_PROMPT_EN_NAME)
        assert row is not None
        assert row["is_active"] == 1
        assert row["prompt_type"] == "search"
        assert "knowledge base assistant" in row["content"]

    def _engine(self, config, state):
        from types import SimpleNamespace

        from kb_agent.core.search import SearchEngine

        fake_llm = SimpleNamespace(is_source_excluded=lambda s: False)
        return SearchEngine(config, state, fake_llm)

    def test_en_query_prefers_active_en_over_ru(self, config, state):
        from kb_agent.core.prompts import (
            AGENT_PROMPT_EN_NAME,
            DEFAULT_PROMPT_NAME,
            ensure_prompt_seeded,
        )

        ensure_prompt_seeded(config, state)
        state.save_prompt(
            prompt_name=DEFAULT_PROMPT_NAME,
            version=2,
            content="RU ACTIVE MARKER",
            prompt_type="search",
            is_active=True,
        )
        state.save_prompt(
            prompt_name=AGENT_PROMPT_EN_NAME,
            version=2,
            content="EN ACTIVE MARKER",
            prompt_type="search",
            is_active=True,
        )
        engine = self._engine(config, state)

        en_query = "What is this text about neural networks and learning in general?"
        ru_query = "Расскажи про нейросети и обучение моделей пожалуйста подробно"
        assert engine._system_prompt_for(en_query, "DEFAULT") == "EN ACTIVE MARKER"
        assert engine._system_prompt_for(ru_query, "DEFAULT") == "RU ACTIVE MARKER"

    def test_en_query_falls_back_to_en_file_before_ru(self, config, state):
        from kb_agent.core.prompts import AGENT_PROMPT_EN_NAME, ensure_prompt_seeded

        ensure_prompt_seeded(config, state)
        # Активного EN в БД нет — должен выбраться файл agent_prompt_en.md,
        # а не активный RU agent_prompt.
        conn = state.connect()
        conn.execute(
            "UPDATE prompt_history SET is_active = 0 WHERE prompt_name = ?",
            (AGENT_PROMPT_EN_NAME,),
        )
        conn.commit()

        engine = self._engine(config, state)
        result = engine._system_prompt_for(
            "What is this text about neural networks and learning in general?", "DEFAULT"
        )
        assert "This prompt is used for LLM search answers" in result


class TestMcpMetrics:
    """kb_metrics: read-only MCP-инструмент со снимком get_metrics."""

    def test_metrics_listed_as_read_only(self):
        import asyncio

        from kb_agent.agents.mcp_server import handle_list_tools

        tools = {t.name: t for t in asyncio.run(handle_list_tools())}
        assert "kb_metrics" in tools
        tool = tools["kb_metrics"]
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.inputSchema["properties"] == {}
        assert tool.outputSchema is not None
        assert "notes_total" in tool.outputSchema["properties"]

    def test_metrics_returns_structured_metrics(self, config, state, monkeypatch):
        import asyncio

        import kb_agent.agents.mcp_server as mcp_server_mod
        from kb_agent.agents.mcp_server import handle_call_tool
        from kb_agent.core.metrics import get_metrics

        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        _index_note(state, "m1", "Заметка про метрики", "Тема", content="текст заметки")

        text, structured = asyncio.run(handle_call_tool("kb_metrics", {}))

        assert structured is not None
        expected = get_metrics(state)
        assert structured["notes_total"] == expected["notes_total"] == 1
        assert structured["queue_by_state"] == expected["queue_by_state"]
        assert structured["embeddings_coverage"] == expected["embeddings_coverage"]
        assert structured["digests_total"] == 0
        assert set(structured) == set(expected)
        text_joined = "\n".join(t.text for t in text if hasattr(t, "text"))
        assert "notes_total" in text_joined


class TestScheduledDigest:
    """KB_DIGEST_ENABLED/KB_DIGEST_SCHEDULE: дайджест в конце process run."""

    def _fake_llm(self, text="# Дайджест\n\nТекст дайджеста."):
        from types import SimpleNamespace

        from kb_agent.processing.llm_client import LLMResponse

        def complete(messages, **kwargs):
            return LLMResponse(
                text=text,
                model=kwargs.get("model"),
                prompt_tokens=1,
                completion_tokens=2,
                latency_ms=1.0,
                error=None,
            )

        return SimpleNamespace(complete=complete)

    def _make_pipeline(self, config, **updates):
        pipeline_config = config.model_copy(update=updates) if updates else config
        pipeline = Pipeline(pipeline_config)
        pipeline.state.init_db()
        pipeline.llm = self._fake_llm()
        return pipeline

    def test_config_defaults_and_env(self, config, monkeypatch):
        from kb_agent.config import AppConfig, load_config

        default = AppConfig()
        assert default.digest_enabled is False
        assert default.digest_schedule == "daily"

        monkeypatch.setenv("KB_DIGEST_ENABLED", "true")
        monkeypatch.setenv("KB_DIGEST_SCHEDULE", "weekly")
        loaded = load_config()
        assert loaded.digest_enabled is True
        assert loaded.digest_schedule == "weekly"

    def test_state_has_digest_created_on(self, state):
        from datetime import datetime, timezone

        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        assert state.has_digest_created_on(today) is False
        state.save_digest("daily", "2026-01-01", today, "/tmp/d.md", "hash")
        assert state.has_digest_created_on(today) is True
        assert state.has_digest_created_on(today, period="daily") is True
        assert state.has_digest_created_on(today, period="weekly") is False
        assert state.has_digest_created_on("2000-01-01") is False

    def test_disabled_by_default_no_digest(self, config):
        pipeline = self._make_pipeline(config)
        try:
            assert pipeline._maybe_build_scheduled_digest() is None
            assert pipeline.state.list_digests() == []
        finally:
            pipeline.close()

    def test_enabled_builds_daily_once(self, config):
        from pathlib import Path

        pipeline = self._make_pipeline(config, digest_enabled=True)
        try:
            path = pipeline._maybe_build_scheduled_digest()
            assert path and Path(path).exists()
            digests = pipeline.state.list_digests()
            assert len(digests) == 1
            assert digests[0]["period"] == "daily"
            # Второй вызов за тот же день — пропуск, нового дайджеста нет.
            assert pipeline._maybe_build_scheduled_digest() is None
            assert len(pipeline.state.list_digests()) == 1
        finally:
            pipeline.close()

    def test_weekly_schedule_and_invalid_schedule(self, config):
        pipeline = self._make_pipeline(config, digest_enabled=True, digest_schedule="weekly")
        try:
            assert pipeline._maybe_build_scheduled_digest() is not None
            assert pipeline.state.list_digests()[0]["period"] == "weekly"
        finally:
            pipeline.close()

        pipeline = self._make_pipeline(config, digest_enabled=True, digest_schedule="hourly")
        try:
            assert pipeline._maybe_build_scheduled_digest() is None
            # Новых дайджестов не появилось: остался только weekly выше
            # (обе pipeline в этом тесте делят один файл БД).
            digests = pipeline.state.list_digests()
            assert len(digests) == 1
            assert digests[0]["period"] == "weekly"
        finally:
            pipeline.close()

    def test_digest_error_does_not_raise(self, config):
        pipeline = self._make_pipeline(config, digest_enabled=True)

        def boom(messages, **kwargs):
            raise RuntimeError("LLM недоступен")

        pipeline.llm.complete = boom
        try:
            assert pipeline._maybe_build_scheduled_digest() is None
        finally:
            pipeline.close()

    def test_run_includes_scheduled_digest(self, config, monkeypatch):
        """Pipeline.run() в конце формирует scheduled-дайджест и кладёт путь в результат."""
        from pathlib import Path

        import kb_agent.processing.pipeline as pipeline_mod
        from kb_agent.sources.manager import SourceCollectionResult

        monkeypatch.setattr(
            pipeline_mod,
            "run_collection",
            lambda config, state: SourceCollectionResult(),
        )
        monkeypatch.setattr(pipeline_mod, "ensure_prompt_seeded", lambda c, s: None)

        pipeline = self._make_pipeline(config, digest_enabled=True)
        # Минимальные заглушки run(): без сбора/обработки, но с реальным scheduled-дайджестом.
        pipeline.llm = self._fake_llm()
        pipeline.llm.privacy_policy_error = lambda: None
        pipeline._process_queue = lambda: {
            "processed": 0,
            "created": 0,
            "updated": 0,
            "skipped": 0,
            "relevance_skipped": 0,
            "failed": 0,
            "merge_suggestions": 0,
        }
        pipeline.catalog.generate = lambda: Path("/tmp/catalog.md")
        pipeline._write_vault_digest = lambda *a, **k: Path("/tmp/digest.md")
        pipeline._load_profile = dict
        try:
            result = pipeline.run()
            assert result["ok"] is True
            assert result["scheduled_digest"]
            assert Path(result["scheduled_digest"]).exists()
            assert len(pipeline.state.list_digests()) == 1
        finally:
            pipeline.close()
