"""Регрессионные тесты исправлений proactive v0.7.1 (блок 6, пункт 1).

Покрывает исправления из аудита v0.7.0→v0.7.1:
- _embed_text_blob: берёт вектор через embedding → vector → res (P0-01).
- _load_note_entities_map: JOIN по e.id (не e.entity_id) + aliases (P0-01).
- _maybe_seed_from_profile: fallback на user.goal (P0-01).
- upsert_project: None=не трогать, []=очистка, сброс embedding_blob при изменении
  текстовых полей (P1-03).
- ack_insight(include_private=False): санитизированный fallback без assert (P0-02).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.proactive_insights import ProactiveInsightEngine
from kb_agent.storage.state import StateManager
from kb_agent.utils.vector_math import pack_vector


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _FakeEmbedRes:
    """EmbeddingResult-подобный объект с полем .embedding (исправление P0-01)."""

    def __init__(self, embedding: list[float]) -> None:
        self.embedding = embedding
        self.model = "fake-model"
        self.dimension = len(embedding)


class _FakeEmbedResVector:
    """Объект только с полем .vector (fallback-ветка _embed_text_blob)."""

    def __init__(self, vector: list[float]) -> None:
        self.vector = vector


class _FakeEmbeddingEngine:
    """Детерминированный движок эмбеддингов для unit-тестов."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors
        self.is_available_called = 0

    def is_available(self) -> bool:
        self.is_available_called += 1
        return True

    def embed(self, text: str, *, is_query: bool = False) -> Any:
        low = text.lower()
        for key, vec in self._vectors.items():
            if key.lower() in low:
                return _FakeEmbedRes(vec)
        return _FakeEmbedRes([0.1, 0.2, 0.3])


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


class _FakeLLM:
    def __init__(self, excluded_sources: set[str] | None = None) -> None:
        self.excluded_sources = excluded_sources or set()

    def is_source_excluded(self, source_id: str | None) -> bool:
        return bool(source_id and source_id in self.excluded_sources)


def _index_note(
    state: StateManager,
    *,
    note_id: str,
    title: str,
    topic: str = "rag",
    tags: str = "rag",
    source_id: str = "src_1",
    content: str = "test content",
    key_claims: str = "important claim",
    confidence: float = 0.85,
    is_private: int = 0,
    created_at: str | None = None,
) -> None:
    ts = created_at or _utc_now()
    conn = state.connect()
    conn.execute(
        """
        INSERT OR REPLACE INTO notes (
            note_id, title, topic, tags, source_id, content,
            key_claims, confidence, is_private, is_archived, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
        """,
        (
            note_id,
            title,
            topic,
            tags,
            source_id,
            content,
            key_claims,
            confidence,
            is_private,
            ts,
            ts,
        ),
    )
    conn.commit()


def _add_entity(state: StateManager, name: str, etype: str = "concept") -> int:
    conn = state.connect()
    conn.execute(
        "INSERT INTO entities (name, type, canonical_name) VALUES (?, ?, ?)",
        (name, etype, name),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM entities WHERE name = ? AND type IS ?", (name, etype)
    ).fetchone()
    return int(row["id"])


def _link_entity(state: StateManager, note_id: str, entity_id: int) -> None:
    conn = state.connect()
    conn.execute(
        "INSERT OR IGNORE INTO note_entities (note_id, entity_id) VALUES (?, ?)",
        (note_id, entity_id),
    )
    conn.commit()


def _add_alias(state: StateManager, alias: str, canonical_entity_id: int) -> None:
    conn = state.connect()
    conn.execute(
        "INSERT INTO entity_aliases (alias_norm, canonical_entity_id) VALUES (?, ?)",
        (alias.lower(), canonical_entity_id),
    )
    conn.commit()


# ------------------------------------------------------------------ embed blob


def test_embed_text_blob_uses_embedding_field(temp_dir: Path) -> None:
    """P0-01: _embed_text_blob берёт вектор из .embedding, а не только из .vector."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        engine = _FakeEmbeddingEngine({"привет": [0.5, 0.5, 0.0]})
        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=engine)
        blob = pie._embed_text_blob("привет мир")
        assert blob is not None
        assert pack_vector([0.5, 0.5, 0.0]) == blob
        assert engine.is_available_called >= 1
    finally:
        state.close()


def test_embed_text_blob_falls_back_to_vector(temp_dir: Path) -> None:
    """P0-01: если нет .embedding, берётся .vector."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        engine = _FakeEmbeddingEngine({})

        # Подменяем embed на объект только с .vector
        def _embed_vector(text: str, *, is_query: bool = False) -> Any:
            return _FakeEmbedResVector([0.9, 0.0, 0.1])

        engine.embed = _embed_vector  # type: ignore[method-assign]
        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=engine)
        blob = pie._embed_text_blob("любой текст")
        assert blob == pack_vector([0.9, 0.0, 0.1])
    finally:
        state.close()


def test_embed_text_blob_returns_none_when_engine_none(temp_dir: Path) -> None:
    """P0-01: при отсутствии embedding_engine возвращается None."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        pie = ProactiveInsightEngine(config=config, state=state, llm=None, embedding_engine=None)
        assert pie._embed_text_blob("текст") is None
    finally:
        state.close()


# ------------------------------------------------------------------ entities map


def test_load_note_entities_map_uses_e_id(temp_dir: Path) -> None:
    """P0-01: карта сущностей собирается через JOIN entities e ON e.id = ne.entity_id."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(state, note_id="n1", title="Заметка 1")
        _index_note(state, note_id="n2", title="Заметка 2")
        e_rag = _add_entity(state, "RAG", "concept")
        e_llm = _add_entity(state, "LLM", "concept")
        _link_entity(state, "n1", e_rag)
        _link_entity(state, "n1", e_llm)
        _link_entity(state, "n2", e_rag)

        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=None)
        mapping = pie._load_note_entities_map()
        assert mapping["n1"] == {"rag", "llm"}
        assert mapping["n2"] == {"rag"}
    finally:
        state.close()


def test_load_note_entities_map_includes_aliases(temp_dir: Path) -> None:
    """P0-01: aliases подтягиваются через entity_aliases.canonical_entity_id."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(state, note_id="n1", title="Заметка 1")
        e_rag = _add_entity(state, "RAG", "concept")
        _link_entity(state, "n1", e_rag)
        _add_alias(state, "ретрив", e_rag)

        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=None)
        mapping = pie._load_note_entities_map()
        assert "ретрив" in mapping["n1"]
        assert "rag" in mapping["n1"]
    finally:
        state.close()


# ------------------------------------------------------------------ seed from profile


def test_maybe_seed_from_profile_uses_user_goal(temp_dir: Path) -> None:
    """P0-01: при пустых active_goals/goals используется user.goal."""
    from kb_agent.utils.slug import slugify

    config = _make_config(temp_dir)
    config.profile_file.parent.mkdir(parents=True, exist_ok=True)
    config.profile_file.write_text(
        "user:\n  goal: Изучить проактивные инсайты\n  language: ru\n",
        encoding="utf-8",
    )
    state = StateManager(config.db_path)
    state.init_db()
    try:
        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=None)
        pie._maybe_seed_from_profile()
        proj = state.proactive.get_project_by_slug(slugify("Изучить проактивные инсайты"))
        assert proj is not None
        assert proj["goal"] == "Изучить проактивные инсайты"
    finally:
        state.close()


def test_maybe_seed_from_profile_active_goals_wins(temp_dir: Path) -> None:
    """P0-01: active_goals приоритетнее user.goal."""
    from kb_agent.utils.slug import slugify

    config = _make_config(temp_dir)
    config.profile_file.parent.mkdir(parents=True, exist_ok=True)
    config.profile_file.write_text(
        "user:\n  active_goals:\n    - Цель из активных goal\n  goal: Изучить проактивные инсайты\n",
        encoding="utf-8",
    )
    state = StateManager(config.db_path)
    state.init_db()
    try:
        llm = _FakeLLM()
        pie = ProactiveInsightEngine(config=config, state=state, llm=llm, embedding_engine=None)
        pie._maybe_seed_from_profile()
        proj = state.proactive.get_project_by_slug(slugify("Цель из активных goal"))
        assert proj is not None
        assert proj["goal"] == "Цель из активных goal"
    finally:
        state.close()


# ------------------------------------------------------------------ upsert_project


def test_upsert_project_none_does_not_overwrite(temp_dir: Path) -> None:
    """P1-03: None в списковых полях не перезаписывает существующее значение."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        proj = state.proactive.upsert_project(
            slug="prj-1",
            title="Проект 1",
            goal="Цель 1",
            chosen_approach=["подход А"],
            known_risks=["риск А"],
        )
        assert proj["chosen_approach"] == ["подход А"]
        assert proj["known_risks"] == ["риск А"]

        # Частичное обновление: только goal, списковые поля None → не трогать.
        updated = state.proactive.upsert_project(
            slug="prj-1",
            title="Проект 1",
            goal="Цель 1 обновлена",
            chosen_approach=None,
            known_risks=None,
        )
        assert updated["goal"] == "Цель 1 обновлена"
        assert updated["chosen_approach"] == ["подход А"]
        assert updated["known_risks"] == ["риск А"]
    finally:
        state.close()


def test_upsert_project_empty_list_clears(temp_dir: Path) -> None:
    """P1-03: [] в списковом поле — явная очистка."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        state.proactive.upsert_project(
            slug="prj-2",
            title="Проект 2",
            goal="Цель 2",
            chosen_approach=["подход А"],
            known_risks=["риск А"],
        )
        updated = state.proactive.upsert_project(
            slug="prj-2",
            title="Проект 2",
            goal="Цель 2",
            chosen_approach=[],
            known_risks=[],
        )
        assert updated["chosen_approach"] == []
        assert updated["known_risks"] == []
    finally:
        state.close()


def test_upsert_project_text_field_change_resets_embedding(temp_dir: Path) -> None:
    """P1-03: изменение спискового текстового поля сбрасывает embedding_blob в None."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        blob = pack_vector([0.1, 0.2, 0.3])
        proj = state.proactive.upsert_project(
            slug="prj-3",
            title="Проект 3",
            goal="Цель 3",
            embedding_blob=blob,
        )
        assert proj["embedding_blob"] == blob

        # Меняем список (списочное текстовое поле), новый эмбеддинг не передаём → сброс.
        updated = state.proactive.upsert_project(
            slug="prj-3",
            title="Проект 3",
            goal="Цель 3",
            chosen_approach=["новый подход"],
            known_risks=None,
        )
        assert updated["chosen_approach"] == ["новый подход"]
        assert updated["embedding_blob"] is None

        # Явный embedding_blob сохраняется.
        updated2 = state.proactive.upsert_project(
            slug="prj-3",
            title="Проект 3",
            goal="Цель 3",
            chosen_approach=None,
            known_risks=None,
            embedding_blob=pack_vector([0.7, 0.8, 0.9]),
        )
        assert updated2["embedding_blob"] == pack_vector([0.7, 0.8, 0.9])
    finally:
        state.close()


# ------------------------------------------------------------------ ack_insight


def test_ack_insight_private_evidence_sanitized_fallback(temp_dir: Path) -> None:
    """P0-02: ack_insight(include_private=False) скрывает приватное доказательство,
    возвращая санитизированный объект без assert.

    Инсайт создаётся с публичным доказательством, затем доказательство становится
    приватным — при чтении с include_private=False инсайт скрывается и возвращается
    санитизированный объект.
    """
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        proj = state.proactive.upsert_project(
            slug="prj-ack",
            title="Проект ACK",
            goal="Цель ACK",
        )
        # Публичная заметка — доказательство (инсайт создастся).
        _index_note(state, note_id="pub-note", title="Публичная", is_private=0)

        ins = state.proactive.create_insight_and_update_trigger(
            project_id=proj["project_id"],
            trigger_type="blind_spot_risk",
            severity="high",
            title="Инсайт с приватным доказательством",
            statement="Секретное утверждение.",
            project_impact="Влияние.",
            recommended_action="Действие.",
            evidence_note_ids=["pub-note"],
            evidence_fingerprint="fp_ack_private",
            embedding_blob=None,
            trigger_score=0.8,
            novelty_score=1.0,
            utility_score=0.9,
        )

        # Делаем доказательство приватным (симуляция смены флага после создания).
        conn = state.connect()
        conn.execute("UPDATE notes SET is_private = 1 WHERE note_id = 'pub-note'")
        conn.commit()

        # include_private=True — инсайт виден (всё показываем).
        full = state.proactive.get_insight(ins["insight_id"], include_private=True)
        assert full is not None

        # include_private=False — инсайт скрыт (приватное доказательство).
        hidden = state.proactive.get_insight(ins["insight_id"], include_private=False)
        assert hidden is None

        # ack с include_private=False — санитизированный fallback без assert.
        res = state.proactive.ack_insight(
            insight_id=ins["insight_id"],
            status="useful",
            include_private=False,
        )
        assert res["insight"] == {"insight_id": ins["insight_id"], "status": "useful"}
        assert "trigger_state" in res
    finally:
        state.close()


def test_ack_insight_public_evidence_returns_full(temp_dir: Path) -> None:
    """P0-02: с публичными доказательствами ack_insight возвращает полный инсайт."""
    config = _make_config(temp_dir)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        proj = state.proactive.upsert_project(
            slug="prj-ack2",
            title="Проект ACK2",
            goal="Цель ACK2",
        )
        _index_note(state, note_id="pub-note2", title="Публичная 2", is_private=0)

        ins = state.proactive.create_insight_and_update_trigger(
            project_id=proj["project_id"],
            trigger_type="gap_closure",
            severity="urgent",
            title="Инсайт разрыва",
            statement="Утверждение разрыва.",
            project_impact="Влияние разрыва.",
            recommended_action="Действие разрыва.",
            evidence_note_ids=["pub-note2"],
            evidence_fingerprint="fp_ack_public",
            embedding_blob=None,
            trigger_score=0.9,
            novelty_score=1.0,
            utility_score=0.95,
        )

        res = state.proactive.ack_insight(
            insight_id=ins["insight_id"],
            status="already_known",
            include_private=False,
        )
        assert res["insight"]["insight_id"] == ins["insight_id"]
        assert res["insight"]["status"] == "already_known"
        assert res["insight"]["evidence_notes"] == [
            {"note_id": "pub-note2", "title": "Публичная 2", "source_id": "src_1"}
        ]
    finally:
        state.close()


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
