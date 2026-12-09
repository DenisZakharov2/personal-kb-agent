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
