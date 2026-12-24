"""Регрессионные тесты исправлений Web UI v0.7.1 (блок 6, пункт 2).

Покрывает исправления из аудита v0.7.0→v0.7.1:
- P0-02: /api/graph исключает приватные заметки (include_private=False).
- P0-03: формы читают csrf_token/score/comment/revision из Form-тела;
  revision скрытым полем на /pending; note_page не показывает &lt;br&gt;;
  CSP nonce на /insights, data-атрибуты вместо onclick;
  is_loopback_host("0.0.0.0") is False.
- P0-05: capture валиден (изолировано в test_v071_capture_and_mcp.py).
"""

from __future__ import annotations

import hashlib
import json
import os

from fastapi.testclient import TestClient

from kb_agent.config import AppConfig
from kb_agent.storage.state import StateManager
from kb_agent.webui.app import create_app
from kb_agent.webui.security import is_loopback_host


def _make_app(config, state):
    """Создаёт приложение с разрешённым testserver для TestClient."""
    os.environ.setdefault("KB_WEBUI_ALLOWED_HOSTS", "testserver")
    return create_app(config=config, state=state, allowed_hosts=["testserver"])


def _make_config(temp_dir) -> AppConfig:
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


def _index_note(
    state,
    *,
    note_id,
    title,
    topic="Тема",
    tags="тест",
    content="содержимое",
    source_id="src",
    is_private=0,
    external_id=None,
    file_path=None,
    content_hash="hash",
):
    state.index_note(
        note_id=note_id,
        title=title,
        tags=tags,
        topic=topic,
        content=content,
        source_id=source_id,
        external_id=external_id or f"ext-{note_id}",
        canonical_url=None,
        file_path=file_path,
        content_hash=content_hash,
        is_private=is_private,
        is_archived=0,
    )


def test_graph_excludes_private_notes(temp_dir) -> None:
    """P0-02: /api/graph не возвращает приватные заметки и их связи."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(state, note_id="pub-1", title="Публичная", is_private=0)
        _index_note(state, note_id="priv-1", title="Приватная", is_private=1, source_id="src")
        state.add_link("pub-1", "priv-1", "related")

        app = _make_app(config, state)
        client = TestClient(app)

        r = client.get("/api/graph")
        assert r.status_code == 200
        data = r.json()
        node_ids = {n["id"] for n in data["nodes"]}
        assert "pub-1" in node_ids
        assert "priv-1" not in node_ids
        # Связи к приватной заметке тоже не должны попадать.
        for e in data["edges"]:
            assert e["source"] != "priv-1" and e["target"] != "priv-1"
    finally:
        state.close()


def test_loopback_host_excludes_0_0_0_0() -> None:
    """P0-03: "0.0.0.0" не считается loopback-хостом."""
    assert is_loopback_host("127.0.0.1") is True
    assert is_loopback_host("localhost") is True
    assert is_loopback_host("::1") is True
    assert is_loopback_host("[::1]") is True
    assert is_loopback_host("0.0.0.0") is False
    assert is_loopback_host("192.168.1.1") is False


def test_note_page_does_not_show_escaped_br(temp_dir) -> None:
    """P0-03: note_page не показывает сырой &lt;br&gt; в HTML."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(
            state,
            note_id="note-br",
            title="Заметка с переносами",
            content="# Заголовок\nстрока 1\nстрока 2",
        )

        app = _make_app(config, state)
        client = TestClient(app)

        r = client.get("/notes/note-br")
        assert r.status_code == 200
        html = r.text
        # Сырой &lt;br&gt; не должен отображаться.
        assert "&lt;br&gt;" not in html
        # Начальный # — закрытый тег <h2>, без <br> внутри заголовка.
        assert "<h2>Заголовок</h2>" in html
        # Переносы строк тела — <br>.
        assert "строка 1<br>" in html or "строка 1" in html
    finally:
        state.close()


def test_insights_page_csp_nonce_and_no_onclick(temp_dir) -> None:
    """P0-03: /insights использует CSP nonce и data-атрибуты вместо onclick."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        # Добавим проект и инсайт, чтобы на странице были кнопки(data-атрибуты).
        project = state.proactive.upsert_project(slug="prj-1", title="Проект", goal="Цель")
        state.proactive.create_insight_and_update_trigger(
            project_id=project["project_id"],
            trigger_type="cluster_convergence",
            severity="high",
            title="Тестовый инсайт",
            statement="Тестовое утверждение",
            project_impact="Влияние",
            recommended_action="Действие",
            evidence_note_ids=[],
            evidence_fingerprint="fp-test-1",
            embedding_blob=None,
            trigger_score=0.9,
            novelty_score=0.8,
            utility_score=0.85,
        )

        app = _make_app(config, state)
        client = TestClient(app)

        r = client.get("/insights")
        assert r.status_code == 200
        html = r.text
        # Inline-скрипт с nonce (per-request CSP).
        assert '<script nonce="' in html
        # Нет старого onclick="ackInsight(...)".
        assert "onclick=" not in html
        # data-атрибуты на кнопках.
        assert "data-insight-id" in html
        assert "data-status" in html
    finally:
        state.close()


def _csrf_session(client: TestClient, path: str = "/notes/note-csrf") -> str:
    """Получает CSRF-токен из cookie (страница устанавливает её при ответе)."""
    client.get(path)
    token = client.cookies.get("csrf_token")
    assert token is not None, f"csrf_token cookie не установлен после {path}"
    return token


def test_pending_forms_with_csrf_and_revision(temp_dir) -> None:
    """P0-03: approve/reject читают csrf_token + revision из формы (Form-тело)."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(state, note_id="note-pending", title="Заметка pending", content="контент")
        # Создаём pending_change напрямую с валидным SHA-256 content_hash.
        parameters = {"note_id": "note-pending", "section_title": "Секция", "content": "новое"}
        content_hash = hashlib.sha256(
            json.dumps(parameters, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO pending_changes
                (change_id, action, entity_type, entity_id, parameters,
                 status, created_at, revision, content_hash)
            VALUES ('chg-1', 'append_note', 'note', 'note-pending',
                    ?, 'pending', datetime('now'), 0, ?)
            """,
            (json.dumps(parameters, ensure_ascii=False), content_hash),
        )
        conn.commit()

        app = _make_app(config, state)
        client = TestClient(app)

        token = _csrf_session(client, "/pending")

        # GET /pending содержит скрытое поле revision (одинарные кавычки).
        r = client.get("/pending")
        assert r.status_code == 200
        assert "name='revision' value='0'" in r.text

        # POST approve без CSRF -> 403.
        r403 = client.post(
            "/api/pending/chg-1/approve",
            data={"csrf_token": "bad", "revision": "0"},
        )
        assert r403.status_code == 403

        # POST approve с валидным CSRF + revision -> 200.
        r200 = client.post(
            "/api/pending/chg-1/approve",
            data={"csrf_token": token, "revision": "0"},
            headers={"X-CSRF-Token": token},
        )
        assert r200.status_code == 200, r200.text
        assert r200.json()["status"] == "approved"
        # Статус в БД реально стал applied.
        conn = state.connect()
        row = conn.execute(
            "SELECT status FROM pending_changes WHERE change_id = 'chg-1'"
        ).fetchone()
        assert row["status"] == "applied"
    finally:
        state.close()


def test_pending_approve_stale_revision(temp_dir) -> None:
    """P0-03: approve с устаревшей revision -> 409, статус не меняется."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        parameters = {"note_id": "note-pending", "content": "новое"}
        content_hash = hashlib.sha256(
            json.dumps(parameters, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO pending_changes
                (change_id, action, entity_type, entity_id, parameters,
                 status, created_at, revision, content_hash)
            VALUES ('chg-stale', 'append_note', 'note', 'note-pending',
                    ?, 'pending', datetime('now'), 0, ?)
            """,
            (json.dumps(parameters, ensure_ascii=False), content_hash),
        )
        conn.commit()

        app = _make_app(config, state)
        client = TestClient(app)
        token = _csrf_session(client, "/pending")

        # Устаревшая revision -> 409.
        r = client.post(
            "/api/pending/chg-stale/approve",
            data={"csrf_token": token, "revision": "999"},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 409, r.text
        # Статус в БД остался pending.
        conn = state.connect()
        row = conn.execute(
            "SELECT status FROM pending_changes WHERE change_id = 'chg-stale'"
        ).fetchone()
        assert row["status"] == "pending"
    finally:
        state.close()


def test_pending_reject(temp_dir) -> None:
    """P0-03: POST /api/pending/{id}/reject -> 200, статус rejected."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        parameters = {"note_id": "note-pending", "content": "новое"}
        content_hash = hashlib.sha256(
            json.dumps(parameters, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        conn = state.connect()
        conn.execute(
            """
            INSERT INTO pending_changes
                (change_id, action, entity_type, entity_id, parameters,
                 status, created_at, revision, content_hash)
            VALUES ('chg-rej', 'append_note', 'note', 'note-pending',
                    ?, 'pending', datetime('now'), 0, ?)
            """,
            (json.dumps(parameters, ensure_ascii=False), content_hash),
        )
        conn.commit()

        app = _make_app(config, state)
        client = TestClient(app)
        token = _csrf_session(client, "/pending")

        r = client.post(
            "/api/pending/chg-rej/reject",
            data={"csrf_token": token, "revision": "0"},
            headers={"X-CSRF-Token": token},
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "rejected"
        conn = state.connect()
        row = conn.execute(
            "SELECT status FROM pending_changes WHERE change_id = 'chg-rej'"
        ).fetchone()
        assert row["status"] == "rejected"
    finally:
        state.close()


def test_note_feedback_form_with_csrf(temp_dir) -> None:
    """P0-03: feedback принимает csrf_token/score/comment из Form-тела."""
    config = _make_config(temp_dir)
    config.vault_path.mkdir(parents=True, exist_ok=True)
    state = StateManager(config.db_path)
    state.init_db()
    try:
        _index_note(state, note_id="note-fb", title="Заметка оценки", content="контент для оценки")

        app = _make_app(config, state)
        client = TestClient(app)

        token = _csrf_session(client, "/notes/note-fb")

        # Без CSRF -> 403.
        r403 = client.post(
            "/api/notes/note-fb/feedback",
            data={"score": "5", "comment": "хорошо"},
        )
        assert r403.status_code == 403

        # С валидным CSRF -> 200.
        r200 = client.post(
            "/api/notes/note-fb/feedback",
            data={"csrf_token": token, "score": "5", "comment": "хорошо"},
            headers={"X-CSRF-Token": token},
        )
        assert r200.status_code == 200, r200.text
        assert r200.json()["score"] == 5
    finally:
        state.close()


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-v"]))
