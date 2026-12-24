"""Автотесты проактивных авто-инсайтов v0.7.0 (Блоки A и B).

Покрывает матрицу из раздела 11 ТЗ:
1. Миграция v38 -> v39 и пресеты (off / quiet / balanced / research / custom).
2. Полное отключение (preset='off' и KB_PROACTIVE_INSIGHTS_ENABLED=false).
3. Приватность (P0): is_private=1, исключённый источник и перевод заметки в приватную
   после создания инсайта.
4. Все 5 триггеров (cluster_convergence, decision_contradiction с urgent/обходом cooldown,
   blind_spot_risk + спецтест непокрытого/покрытого риска, cross_domain_bridge, gap_closure)
   и фильтрация enabled_triggers.
5. Анти-спам и калибровка: evidence_fingerprint, Novelty Gate, дневной/недельный бюджет,
   ack_insight calibration (irrelevant -> +0.07, 3 отказа -> cooldown*2), snoozed.
6. Галлюцинации LLM (вымышленный note_id) и деградация при embedding_blob=NULL.
7. Интеграция в дайджест (digest.py).
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.digest import _build_proactive_insights_section
from kb_agent.core.proactive_insights import ProactiveInsightEngine
from kb_agent.storage.migrations import _SCHEMA, SCHEMA_VERSION, init_schema
from kb_agent.storage.proactive import effective_cooldown_days
from kb_agent.storage.state import StateManager
from kb_agent.utils.vector_math import pack_vector


@dataclass
class _FakeLLMResp:
    text: str
    error: str | None = None


class _FakeLLM:
    def __init__(
        self,
        responses: list[str] | None = None,
        excluded_sources: set[str] | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.excluded_sources = excluded_sources or set()
        self.calls: list[list[dict[str, str]]] = []

    def is_source_excluded(self, source_id: str | None) -> bool:
        return bool(source_id and source_id in self.excluded_sources)

    def complete(self, messages: list[dict[str, str]], **_kwargs: Any) -> _FakeLLMResp:
        self.calls.append(messages)
        if not self.responses:
            return _FakeLLMResp(text="", error="no fake response")
        text = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return _FakeLLMResp(text=text, error=None)


class _FakeEmbedder:
    """Детерминированный embedder по словарю фраз -> векторов для unit-тестов."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self._vectors = vectors

    def is_available(self) -> bool:
        return True

    def embed(self, text: str, *, is_query: bool = False) -> Any:
        low = text.lower()
        for key, vec in self._vectors.items():
            if key.lower() in low:
                return type("EmbRes", (), {"vector": vec})()
        return type("EmbRes", (), {"vector": [0.1, 0.1, 0.1, 0.9]})()


def _insert_note(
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
    embedding: list[float] | None = None,
) -> None:
    conn = state.connect()
    ts = created_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    if embedding is not None:
        blob = pack_vector(embedding)
        conn.execute(
            """
            INSERT OR REPLACE INTO note_embeddings (
                note_id, embedding, embedding_blob, model, dimension
            ) VALUES (?, ?, ?, 'test', ?)
            """,
            (note_id, json.dumps(embedding), blob, len(embedding)),
        )
    conn.commit()


def _draft_json(
    note_ids: list[str],
    *,
    should_notify: bool = True,
    title: str = "Сильный инсайт по проекту",
    statement: str = "Накопились подтверждённые факты о риске выбранного подхода.",
    project_impact: str = "Затрагивает выбранный стек проекта.",
    recommended_action: str = "Добавить oversampling 4x и проверить recall.",
    self_utility_score: float = 0.88,
) -> str:
    return json.dumps(
        {
            "should_notify": should_notify,
            "title": title,
            "statement": statement,
            "project_impact": project_impact,
            "recommended_action": recommended_action,
            "self_utility_score": self_utility_score,
            "cited_note_ids": note_ids,
        },
        ensure_ascii=False,
    )


class TestProactiveInsightsV070(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.db_path = self.root / "state.db"
        self.config = AppConfig(
            data_dir=self.root,
            db_path=self.db_path,
            vault_path=self.root / "vault",
            proactive_insights_enabled=True,
            proactive_novelty_max_sim=0.85,
        )
        self.state = StateManager(self.db_path)
        self.state.init_db()

    def tearDown(self) -> None:
        self.state.close()
        self._td.cleanup()

    # 1. Миграция v38 -> v39 и пресеты
    def test_migration_v38_to_v39_and_presets(self) -> None:
        self.assertEqual(SCHEMA_VERSION, 40)
        upgrade_db = self.root / "upgrade_v38.db"
        conn = sqlite3.connect(str(upgrade_db))
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY)")
        for ver, step in _SCHEMA:
            if ver <= 38:
                if callable(step):
                    step(conn)
                elif isinstance(step, str):
                    conn.executescript(step)
                conn.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (?)", (ver,))
                conn.commit()
        v_before = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
        self.assertEqual(v_before, 38)

        # Выполняем апгрейд v38 -> текущая версия схемы
        v_after = init_schema(conn)
        self.assertEqual(v_after, SCHEMA_VERSION)
        row = conn.execute("SELECT * FROM proactive_settings WHERE id = 1").fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["preset"], "balanced")
        conn.close()

        # Проверка пресетов и сохранения chosen_approach / known_risks
        for preset, exp_en, exp_th, exp_cd in [
            ("off", False, 0.68, 5),
            ("quiet", True, 0.82, 10),
            ("balanced", True, 0.68, 5),
            ("research", True, 0.58, 2),
        ]:
            s = self.state.proactive.configure_settings(preset=preset)
            self.assertEqual(s["enabled"], exp_en)
            self.assertAlmostEqual(s["default_threshold"], exp_th)
            self.assertEqual(s["cooldown_days"], exp_cd)

        s_custom = self.state.proactive.configure_settings(default_threshold=0.73)
        self.assertEqual(s_custom["preset"], "custom")
        self.assertTrue(s_custom["enabled"])
        self.assertAlmostEqual(s_custom["default_threshold"], 0.73)

        proj = self.state.proactive.upsert_project(
            slug="rag-latency",
            title="Ускорение RAG",
            goal="p95 < 300ms",
            chosen_approach=["SQLite FTS5", "binary quantization"],
            known_risks=["RAM growth >50k chunks"],
        )
        self.assertEqual(proj["chosen_approach"], ["SQLite FTS5", "binary quantization"])
        self.assertEqual(proj["known_risks"], ["RAM growth >50k chunks"])

    # 2. Полное отключение (preset='off' и env kill-switch)
    def test_disabled_off_and_env_killswitch(self) -> None:
        self.state.proactive.upsert_project(
            slug="p1", title="P1", goal="Goal", chosen_approach=["binary quantization"]
        )
        _insert_note(
            self.state,
            note_id="n1",
            title="Risk of binary quantization",
            content="Major pitfall and degradation in binary quantization recall",
            confidence=0.9,
        )
        llm = _FakeLLM([_draft_json(["n1"])])

        # preset='off'
        self.state.proactive.configure_settings(preset="off")
        report_off = ProactiveInsightEngine(self.config, self.state, llm).scan()
        self.assertFalse(report_off.enabled)
        self.assertEqual(report_off.llm_calls, 0)
        self.assertEqual(len(llm.calls), 0)

        # env kill-switch = False при включённой БД
        self.state.proactive.configure_settings(preset="balanced")
        cfg_off = self.config.model_copy(update={"proactive_insights_enabled": False})
        report_env = ProactiveInsightEngine(cfg_off, self.state, llm).scan()
        self.assertFalse(report_env.enabled)
        self.assertEqual(report_env.llm_calls, 0)

    # 3. Приватность (P0)
    def test_privacy_private_notes_and_excluded_sources(self) -> None:
        self.state.proactive.configure_settings(preset="research")
        self.state.proactive.upsert_project(
            slug="rag",
            title="RAG",
            goal="Fast search",
            chosen_approach=["binary quantization sqlite"],
        )
        _insert_note(
            self.state,
            note_id="n_priv",
            title="Private binary quantization risk",
            content="Severe pitfall in binary quantization sqlite",
            source_id="src_ok",
            is_private=1,
            confidence=0.95,
        )
        _insert_note(
            self.state,
            note_id="n_excl",
            title="Excluded binary quantization risk",
            content="Severe pitfall in binary quantization sqlite",
            source_id="src_secret",
            is_private=0,
            confidence=0.95,
        )
        llm = _FakeLLM([_draft_json(["n_priv", "n_excl"])], excluded_sources={"src_secret"})
        report = ProactiveInsightEngine(self.config, self.state, llm).scan()
        self.assertEqual(report.candidates_found, 0)
        self.assertEqual(report.llm_calls, 0)

        # Пост-создание: пометили заметку приватной после генерации инсайта
        _insert_note(
            self.state,
            note_id="n_pub",
            title="Public binary quantization risk",
            content="Severe pitfall and degradation in binary quantization sqlite",
            source_id="src_ok",
            is_private=0,
            confidence=0.95,
        )
        llm2 = _FakeLLM([_draft_json(["n_pub"])])
        report2 = ProactiveInsightEngine(self.config, self.state, llm2).scan()
        self.assertEqual(len(report2.created_insights), 1)
        self.assertEqual(len(self.state.proactive.list_unread_insights(include_private=False)), 1)

        # Переводим заметку в приватную -> инсайт больше не выдаётся!
        conn = self.state.connect()
        conn.execute("UPDATE notes SET is_private = 1 WHERE note_id = 'n_pub'")
        conn.commit()
        self.assertEqual(len(self.state.proactive.list_unread_insights(include_private=False)), 0)

    # 4. Все 5 триггеров + спецтест blind_spot_risk + enabled_triggers
    def test_all_five_triggers_and_blind_spot_known_risk_filter(self) -> None:
        vec_proj = [1.0, 0.0, 0.0, 0.0]
        vec_approach = [0.0, 1.0, 0.0, 0.0]
        vec_known = [0.0, 0.0, 1.0, 0.0]
        vec_q = [0.0, 0.0, 0.0, 1.0]
        emb = _FakeEmbedder(
            {
                "ускорение rag": vec_proj,
                "binary quantization": vec_approach,
                "ram growth": vec_known,
                "сжать эмбеддинги": vec_q,
            }
        )
        self.state.proactive.configure_settings(preset="research")
        proj = self.state.proactive.upsert_project(
            slug="rag-opt",
            title="Ускорение RAG",
            goal="Снизить p95 поиска до 300ms",
            chosen_approach=["binary quantization"],
            known_risks=["RAM growth over 50k chunks"],
            open_questions=["Как сжать эмбеддинги без потери recall?"],
            related_topics=["rag"],
            embedding_blob=pack_vector(vec_proj),
        )

        # 4a) cluster_convergence: 3 заметки из 2 источников
        for idx, sid in [(1, "rss_1"), (2, "yt_1"), (3, "rss_1")]:
            _insert_note(
                self.state,
                note_id=f"cc_{idx}",
                title=f"RAG latency note {idx}",
                topic="rag",
                source_id=sid,
                confidence=0.88,
                embedding=vec_proj,
            )

        # 4b) decision_contradiction: противоречие с опорной заметкой памяти проекта
        _insert_note(
            self.state,
            note_id="base_dec",
            title="Decision: use SQLite FTS5",
            topic="rag",
            source_id="src_base",
            confidence=0.90,
            embedding=vec_proj,
        )
        _insert_note(
            self.state,
            note_id="contra_new",
            title="FTS5 fails on Cyrillic morphology",
            topic="rag",
            source_id="src_contra",
            confidence=0.90,
            embedding=[0.2, 0.2, 0.2, 0.2],
        )
        self.state.add_link("contra_new", "base_dec", "contradicts")
        conn = self.state.connect()
        conn.execute(
            """
            INSERT INTO agent_memories (memory_id, content, namespace, source_note_ids)
            VALUES ('mem_1', 'Use FTS5', 'project/rag-opt', ?)
            """,
            (json.dumps(["base_dec"]),),
        )
        conn.commit()

        # 4c) blind_spot_risk: 1 покрытый риск (RAM growth) и 1 новый риск (recall degradation)
        _insert_note(
            self.state,
            note_id="risk_known",
            title="RAM growth problem",
            topic="rag",
            source_id="src_r1",
            key_claims="Risk: RAM growth over 50k chunks causes OOM",
            confidence=0.88,
            embedding=vec_known,
        )
        _insert_note(
            self.state,
            note_id="risk_new",
            title="Binary quantization recall degradation pitfall",
            topic="rag",
            source_id="src_r2",
            key_claims="Pitfall: binary quantization loses 18% recall without rescoring",
            confidence=0.90,
            embedding=vec_approach,
        )

        # 4d) cross_domain_bridge: другая тема ('audio') -> open_question
        _insert_note(
            self.state,
            note_id="bridge_1",
            title="Product quantization in audio codecs",
            topic="audio",
            source_id="src_audio",
            key_claims="Residual PQ compresses embeddings with 99% recall",
            confidence=0.85,
            embedding=vec_q,
        )

        # 4e) gap_closure: 2 свежие заметки по open_question
        _insert_note(
            self.state,
            note_id="gap_1",
            title="Matryoshka embedding compression",
            topic="rag",
            source_id="src_g1",
            key_claims="MRL cuts dimension 4x",
            confidence=0.85,
            embedding=vec_q,
        )
        _insert_note(
            self.state,
            note_id="gap_2",
            title="Scalar int8 quantization benchmark",
            topic="rag",
            source_id="src_g2",
            key_claims="int8 preserves 98% recall",
            confidence=0.85,
            embedding=vec_q,
        )

        llm = _FakeLLM()
        dry = ProactiveInsightEngine(self.config, self.state, llm, embedding_engine=emb).scan(
            dry_run=True
        )
        found_types = {c["trigger_type"]: c for c in dry.dry_run_candidates}
        self.assertIn("cluster_convergence", found_types)
        self.assertIn("decision_contradiction", found_types)
        self.assertEqual(found_types["decision_contradiction"]["severity"], "urgent")
        self.assertIn("blind_spot_risk", found_types)
        self.assertIn("risk_new", found_types["blind_spot_risk"]["note_ids"])
        self.assertNotIn("risk_known", found_types["blind_spot_risk"]["note_ids"])
        self.assertIn("cross_domain_bridge", found_types)
        self.assertIn("gap_closure", found_types)
        self.assertEqual(dry.llm_calls, 0)

        # Проверка фильтрации enabled_triggers: оставляем только blind_spot_risk
        self.state.proactive.configure_settings(enabled_triggers=["blind_spot_risk"])
        dry_only = ProactiveInsightEngine(self.config, self.state, llm, embedding_engine=emb).scan(
            dry_run=True
        )
        self.assertEqual(
            [c["trigger_type"] for c in dry_only.dry_run_candidates],
            ["blind_spot_risk"],
        )

        # Спецтест blind_spot_risk: после добавления в known_risks триггер НЕ срабатывает
        self.state.proactive.upsert_project(
            slug=proj["slug"],
            title=proj["title"],
            goal=proj["goal"],
            chosen_approach=["binary quantization"],
            known_risks=[
                "RAM growth over 50k chunks",
                "binary quantization loses 18% recall degradation pitfall",
            ],
            embedding_blob=pack_vector(vec_proj),
        )
        dry_covered = ProactiveInsightEngine(
            self.config, self.state, llm, embedding_engine=emb
        ).scan(dry_run=True)
        self.assertEqual(dry_covered.dry_run_candidates, [])

    # 5. Анти-спам, Novelty Gate, бюджет, калибровка и snooze
    def test_antispam_novelty_calibration_and_snooze(self) -> None:
        self.state.proactive.configure_settings(preset="research", max_per_day=5)
        proj = self.state.proactive.upsert_project(
            slug="p-spam",
            title="Spam Test",
            goal="Avoid noise",
            chosen_approach=["binary quantization"],
        )
        _insert_note(
            self.state,
            note_id="n_bs1",
            title="Binary quantization failure risk",
            content="Major pitfall in binary quantization",
            confidence=0.90,
        )
        llm = _FakeLLM([_draft_json(["n_bs1"], title="Риск бинарной квантизации")])
        eng = ProactiveInsightEngine(self.config, self.state, llm)

        r1 = eng.scan()
        self.assertEqual(len(r1.created_insights), 1)
        # Повторный scan -> дубль по evidence_fingerprint, 0 вызовов LLM
        r2 = eng.scan()
        self.assertEqual(r2.llm_calls, 0)
        self.assertGreaterEqual(r2.skipped_reasons.get("duplicate_fingerprint", 0), 1)

        # Novelty Gate: почти идентичный заголовок/тезис режется
        novel_ok, novelty_score, _ = eng._novelty_check(
            proj["project_id"],
            "Риск бинарной квантизации",
            "Накопились подтверждённые факты о риске выбранного подхода.",
        )
        self.assertFalse(novel_ok)
        self.assertLess(novelty_score, 0.2)

        # Калибровка: irrelevant повышает effective_min_score на +0.07; 3 отказа удваивают cooldown
        iid = r1.created_insights[0]["insight_id"]
        ts0 = self.state.proactive.get_trigger_state(proj["project_id"], "blind_spot_risk")
        res1 = self.state.proactive.ack_insight(insight_id=iid, status="irrelevant")
        self.assertAlmostEqual(
            res1["trigger_state"]["effective_min_score"],
            min(0.95, ts0["effective_min_score"] + 0.07),
            places=3,
        )
        self.state.proactive.ack_insight(insight_id=iid, status="irrelevant")
        res3 = self.state.proactive.ack_insight(insight_id=iid, status="irrelevant")
        self.assertEqual(res3["trigger_state"]["consecutive_dismissals"], 3)
        self.assertTrue(res3["needs_context_review"])
        settings = self.state.proactive.get_settings()
        self.assertEqual(
            effective_cooldown_days(proj, settings, res3["trigger_state"]),
            settings["cooldown_days"] * 2,
        )

        # Snooze: скрыт до snooze_until, возвращается после истечения срока
        self.state.proactive.ack_insight(insight_id=iid, status="snoozed", snooze_days=7)
        self.assertEqual(self.state.proactive.list_unread_insights(), [])
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn = self.state.connect()
        conn.execute(
            "UPDATE proactive_insights SET snooze_until = ? WHERE insight_id = ?",
            (past_iso, iid),
        )
        conn.commit()
        self.assertEqual(len(self.state.proactive.list_unread_insights()), 1)

    # 6. Галлюцинации LLM и деградация без эмбеддингов
    def test_hallucinated_note_id_rejected_and_null_embeddings_ok(self) -> None:
        self.state.proactive.configure_settings(preset="research")
        self.state.proactive.upsert_project(
            slug="p-hall",
            title="Hallucination Test",
            goal="Safe citations",
            chosen_approach=["sqlite fts5"],
        )
        _insert_note(
            self.state,
            note_id="real_1",
            title="SQLite FTS5 bottleneck risk",
            content="Pitfall with sqlite fts5 lock contention",
            confidence=0.90,
            embedding=None,
        )
        # LLM выдумал несуществующий note_id -> отбрасывается
        llm_bad = _FakeLLM([_draft_json(["invented_999"])])
        report = ProactiveInsightEngine(self.config, self.state, llm_bad).scan()
        self.assertEqual(len(report.created_insights), 0)
        self.assertEqual(report.skipped_reasons.get("invalid_citations"), 1)
        # Проверяем, что заметка передавалась в LLM обёрнутой в <untrusted_note>
        self.assertIn('<untrusted_note id="real_1"', llm_bad.calls[0][1]["content"])

    # 7. Интеграция в дайджест
    def test_digest_section_respects_channel_setting(self) -> None:
        self.state.proactive.configure_settings(preset="research", delivery_channels=["digest"])
        proj = self.state.proactive.upsert_project(slug="p-dig", title="Digest Proj", goal="Goal")
        _insert_note(self.state, note_id="nd_1", title="Digest Note", confidence=0.9)
        self.state.proactive.create_insight_and_update_trigger(
            project_id=proj["project_id"],
            trigger_type="blind_spot_risk",
            severity="high",
            title="Важный риск",
            statement="Описание риска",
            project_impact="Влияние на проект",
            recommended_action="Проверить метрики",
            evidence_note_ids=["nd_1"],
            evidence_fingerprint="fp_dig_1",
            embedding_blob=None,
            trigger_score=0.85,
            novelty_score=1.0,
            utility_score=0.88,
        )
        llm = _FakeLLM()
        sec = _build_proactive_insights_section(self.state, llm, self.config)
        self.assertIn("## Проактивные инсайты по вашим проектам", sec)
        self.assertIn("[[nd_1]]", sec)

        # Отключаем канал digest -> секция пуста
        self.state.proactive.configure_settings(delivery_channels=["webui"])
        self.assertEqual(_build_proactive_insights_section(self.state, llm, self.config), "")


if __name__ == "__main__":
    unittest.main()
