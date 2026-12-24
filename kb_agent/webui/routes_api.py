"""API маршруты Web UI (Трек D2).

Эндпоинты:
- GET /api/health — метрики KB
- GET /api/search — поиск заметок
- GET /api/notes/{note_id} — данные заметки (JSON)
- GET /api/pending — список pending_changes
- POST /api/pending/{id}/approve — подтверждение pending
- POST /api/pending/{id}/reject — отклонение pending
- POST /api/notes/{note_id}/feedback — оценка 1-5
- GET /api/graph — подграф знаний
- GET /api/stats/llm — статистика LLM
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import anyio
from fastapi import APIRouter, HTTPException, Query, Request

from kb_agent.core.metrics import get_metrics
from kb_agent.storage.pending import PendingManager
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.webui.security import verify_csrf_token

logger = setup_logger("kb_agent.webui.routes_api")

router = APIRouter()


def _fresh_state(request: Request) -> StateManager:
    """Новый StateManager на запрос (db_path из состояния приложения)."""
    db_path = request.app.state.kb_db_path
    return StateManager(Path(db_path))


async def _form_or_json(request: Request) -> dict[str, Any]:
    """Читает параметры из Form (application/x-www-form-urlencoded) или JSON-тела.

    Браузерные формы посылают csrf_token/score/comment/revision в теле POST;
    MCP/JS клиенты — JSON. Битый JSON возвращает HTTP 400, а не пустой словарь.
    """
    content_type = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type:
        raw_bytes = await request.body()
        if not raw_bytes.strip():
            return {}
        try:
            raw = json.loads(raw_bytes)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        if not isinstance(raw, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        return raw
    if "application/x-www-form-urlencoded" in content_type or "multipart/form-data" in content_type:
        try:
            form = await request.form()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="invalid form body") from exc
        return {k: v for k, v in form.items()}
    body = await request.body()
    if not body.strip():
        return {}
    try:
        raw = json.loads(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid request body") from exc
    if not isinstance(raw, dict):
        raise HTTPException(status_code=400, detail="request body must be an object")
    return raw


# ------------------------------------------------------------------ health


@router.get("/api/health")
def api_health(request: Request) -> Any:
    fresh_state = _fresh_state(request)
    try:
        return get_metrics(fresh_state)
    finally:
        fresh_state.close()


# ------------------------------------------------------------------ search


@router.get("/api/search")
def api_search(
    request: Request,
    q: str = Query(default=""),
    limit: int = Query(default=20, ge=1, le=100),
) -> Any:
    fresh_state = _fresh_state(request)
    try:
        rows = fresh_state.search(q, limit=limit, include_private=False) if q.strip() else []
    finally:
        fresh_state.close()
    return {
        "query": q,
        "results": [
            {
                "note_id": r.get("note_id"),
                "title": r.get("title"),
                "topic": r.get("topic"),
                "tags": r.get("tags"),
                "snippet": (r.get("content") or "")[:300],
            }
            for r in rows
        ],
    }


# ------------------------------------------------------------------ note


@router.get("/api/notes/{note_id}")
def api_note(request: Request, note_id: str) -> Any:
    fresh_state = _fresh_state(request)
    try:
        note = fresh_state.get_note(note_id)
    finally:
        fresh_state.close()
    if note is None or note.get("is_private"):
        raise HTTPException(status_code=404, detail="note not found")
    return note


# ------------------------------------------------------------------ pending


@router.get("/api/pending")
def api_pending(request: Request) -> Any:
    """Список активных pending_changes."""
    fresh_state = _fresh_state(request)
    try:
        rows = (
            fresh_state.db.connect()
            .execute(
                """
            SELECT change_id, action, entity_type, entity_id, parameters,
                   status, created_at, diff, reject_reason
            FROM pending_changes
            WHERE status = 'pending'
            ORDER BY created_at DESC
            """
            )
            .fetchall()
        )
    finally:
        fresh_state.close()
    return {
        "pending": [
            {
                "change_id": r["change_id"],
                "action": r["action"],
                "entity_type": r["entity_type"],
                "entity_id": r["entity_id"],
                "parameters": r["parameters"],
                "status": r["status"],
                "created_at": r["created_at"],
                "diff": r["diff"],
                "reject_reason": r["reject_reason"],
            }
            for r in rows
        ]
    }


def _approve_pending_sync(request: Request, change_id: str, revision: int) -> None:
    """Синхронная часть подтверждения pending (выполняется в worker-потоке)."""
    fresh_state = _fresh_state(request)
    try:
        pm = PendingManager(fresh_state, config=request.app.state.kb_config)
        row = (
            fresh_state.db.connect()
            .execute(
                "SELECT status FROM pending_changes WHERE change_id = ?",
                (change_id,),
            )
            .fetchone()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="pending change not found")
        if row["status"] != "pending":
            raise HTTPException(status_code=400, detail="pending change already processed")

        applied = pm.confirm_change(change_id, revision=revision)
        if not applied:
            raise HTTPException(
                status_code=409,
                detail="conflict: revision mismatch — pending change was already applied or modified",
            )
    except HTTPException:
        raise
    except Exception:  # pragma: no cover - защита от неожиданных ошибок
        logger.exception("Ошибка при подтверждении pending %s", change_id)
        raise HTTPException(status_code=500, detail="pending change not applied")
    finally:
        fresh_state.close()


@router.post("/api/pending/{change_id}/approve")
async def api_pending_approve(
    request: Request,
    change_id: str,
) -> Any:
    """Подтверждает pending-запрос через PendingManager.confirm_change.

    Использует клиентскую ``revision`` (оптимистичная блокировка): если не
    передана — HTTP 400. При несовпадении ревизии ``confirm_change`` вернёт
    False → HTTP 409 Conflict (запись в БД не меняется).
    """
    body = await _form_or_json(request)
    csrf_token = str(body.get("csrf_token") or "")
    if not verify_csrf_token(request, csrf_token or None):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    revision = body.get("revision")
    if revision is None:
        raise HTTPException(status_code=400, detail="revision is required")
    if isinstance(revision, bool):
        raise HTTPException(status_code=422, detail="revision must be an integer")
    try:
        revision_int = int(revision)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="revision must be an integer")

    await anyio.to_thread.run_sync(_approve_pending_sync, request, change_id, revision_int)
    return {"status": "approved", "change_id": change_id}


def _reject_pending_sync(request: Request, change_id: str, revision: int | None) -> None:
    """Синхронная часть отклонения pending (выполняется в worker-потоке)."""
    fresh_state = _fresh_state(request)
    try:
        pm = PendingManager(fresh_state, config=request.app.state.kb_config)
        row = (
            fresh_state.db.connect()
            .execute(
                "SELECT status FROM pending_changes WHERE change_id = ?",
                (change_id,),
            )
            .fetchone()
        )
        if row is None:
            raise HTTPException(status_code=404, detail="pending change not found")
        if row["status"] != "pending":
            raise HTTPException(status_code=400, detail="pending change already processed")

        rejected = pm.reject_change(change_id, revision=revision)
        if not rejected:
            raise HTTPException(
                status_code=409,
                detail="conflict: revision mismatch — pending change was already modified",
            )
    except HTTPException:
        raise
    except Exception:  # pragma: no cover - защита от неожиданных ошибок
        logger.exception("Ошибка при отклонении pending %s", change_id)
        raise HTTPException(status_code=500, detail="pending change not rejected")
    finally:
        fresh_state.close()


@router.post("/api/pending/{change_id}/reject")
async def api_pending_reject(
    request: Request,
    change_id: str,
) -> Any:
    """Отклоняет pending-запрос через PendingManager.reject_change с проверкой revision."""
    body = await _form_or_json(request)
    csrf_token = str(body.get("csrf_token") or "")
    if not verify_csrf_token(request, csrf_token or None):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    revision_raw = body.get("revision")
    if revision_raw is None:
        raise HTTPException(status_code=400, detail="revision is required")
    if isinstance(revision_raw, bool):
        raise HTTPException(status_code=422, detail="revision must be an integer")
    try:
        revision = int(revision_raw)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="revision must be an integer")

    await anyio.to_thread.run_sync(_reject_pending_sync, request, change_id, revision)
    return {"status": "rejected", "change_id": change_id}


# ------------------------------------------------------------------ feedback


def _save_note_feedback_sync(request: Request, note_id: str, score: int, comment: str) -> None:
    """Синхронная часть сохранения оценки заметки (worker-поток)."""
    fresh_state = _fresh_state(request)
    try:
        note = fresh_state.get_note(note_id)
        if note is None or note.get("is_private"):
            raise HTTPException(status_code=404, detail="note not found")
        fresh_state.add_feedback(note_id=note_id, score=score, comment=comment)
    finally:
        fresh_state.close()


@router.post("/api/notes/{note_id}/feedback")
async def api_note_feedback(
    request: Request,
    note_id: str,
) -> Any:
    """Сохраняет оценку 1-5 и комментарий в feedback."""
    body = await _form_or_json(request)
    csrf_token = str(body.get("csrf_token") or "")
    if not verify_csrf_token(request, csrf_token or None):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    score_raw = body.get("score")
    if isinstance(score_raw, bool):
        score = None
    else:
        try:
            score = int(score_raw) if score_raw is not None else None
        except (TypeError, ValueError):
            score = None
    comment = str(body.get("comment") or "")
    if score is None or not (1 <= score <= 5):
        raise HTTPException(status_code=422, detail="score must be 1..5")

    await anyio.to_thread.run_sync(_save_note_feedback_sync, request, note_id, score, comment)
    return {"status": "ok", "note_id": note_id, "score": score}


# ------------------------------------------------------------------ graph


@router.get("/api/graph")
def api_graph(
    request: Request,
    topic: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
) -> Any:
    """Подграф знаний (nodes/edges) для интерактивной визуализации."""
    fresh_state = _fresh_state(request)
    try:
        from kb_agent.core.graph import build_graph

        graph = build_graph(fresh_state, include_private=False)
    finally:
        fresh_state.close()

    nodes = graph.get("nodes", [])
    edges = graph.get("edges", [])

    if topic:
        topic_nodes = {n["id"] for n in nodes if n.get("topic") == topic}
        nodes = [n for n in nodes if n.get("topic") == topic or n["id"] in topic_nodes]
        edges = [e for e in edges if e["source"] in topic_nodes and e["target"] in topic_nodes]

    return {
        "nodes": nodes[:limit],
        "edges": edges[:limit],
    }


# ------------------------------------------------------------------ stats/llm


@router.get("/api/stats/llm")
def api_stats_llm(request: Request) -> Any:
    """Агрегаты из generation_log: вызовы, ошибки, латентность, токены по дням и моделям."""
    fresh_state = _fresh_state(request)
    try:
        rows = (
            fresh_state.db.connect()
            .execute(
                """
            SELECT
                DATE(created_at) as day,
                model,
                COUNT(*) as calls,
                SUM(CASE WHEN latency_ms > 0 THEN 1 ELSE 0 END) as successful,
                AVG(latency_ms) as avg_latency_ms,
                SUM(prompt_tokens) as prompt_tokens,
                SUM(completion_tokens) as completion_tokens
            FROM generation_log
            GROUP BY DATE(created_at), model
            ORDER BY day DESC
            LIMIT 100
            """
            )
            .fetchall()
        )
    finally:
        fresh_state.close()
    return {
        "stats": [
            {
                "day": r["day"],
                "model": r["model"],
                "calls": r["calls"],
                "successful": r["successful"],
                "avg_latency_ms": round(r["avg_latency_ms"] or 0, 2),
                "prompt_tokens": r["prompt_tokens"],
                "completion_tokens": r["completion_tokens"],
            }
            for r in rows
        ]
    }


# ------------------------------------------------------ proactive insights (v0.7.0)


@router.get("/api/insights/unread")
def api_insights_unread(
    request: Request,
    project_slug: str | None = Query(default=None),
    limit: int = Query(default=10, ge=1, le=50),
) -> Any:
    """Список непрочитанных проактивных инсайтов (только не-приватные)."""
    fresh_state = _fresh_state(request)
    try:
        fresh_state.init_db()
        settings = fresh_state.proactive.get_settings()
        if not settings["enabled"] or settings["preset"] == "off":
            return {
                "enabled": False,
                "preset": settings["preset"],
                "unread_count": 0,
                "insights": [],
            }
        items = fresh_state.proactive.list_unread_insights(
            project_slug=project_slug,
            limit=limit,
            include_private=False,
        )
        return {
            "enabled": True,
            "preset": settings["preset"],
            "delivery_channels": settings["delivery_channels"],
            "unread_count": len(items),
            "insights": items,
        }
    finally:
        fresh_state.close()


def _ack_insight_sync(
    request: Request,
    insight_id: str,
    status: str,
    snooze_days: int,
    user_note: str | None,
) -> dict[str, Any]:
    """Синхронная часть фиксации реакции на инсайт (worker-поток)."""
    fresh_state = _fresh_state(request)
    try:
        fresh_state.init_db()
        try:
            return fresh_state.proactive.ack_insight(
                insight_id=insight_id,
                status=status,
                snooze_days=snooze_days,
                user_note=user_note,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        fresh_state.close()


@router.post("/api/insights/{insight_id}/ack")
async def api_insights_ack(
    request: Request,
    insight_id: str,
) -> Any:
    """Фиксация реакции пользователя на проактивный инсайт (с CSRF-защитой)."""
    body = await _form_or_json(request)
    token = str(body.get("csrf_token")) if body.get("csrf_token") else None
    if not verify_csrf_token(request, token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    status = str(body.get("status") or "").strip()
    raw_snooze = body.get("snooze_days")
    if raw_snooze is None or raw_snooze == "":
        snooze_days = 7
    elif isinstance(raw_snooze, bool):
        raise HTTPException(status_code=422, detail="snooze_days must be an integer in 1..365")
    else:
        try:
            snooze_days = int(raw_snooze)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="snooze_days must be an integer in 1..365")
    if not (1 <= snooze_days <= 365):
        raise HTTPException(status_code=422, detail="snooze_days must be in range 1..365")
    user_note = str(body.get("user_note")) if body.get("user_note") is not None else None

    return await anyio.to_thread.run_sync(
        _ack_insight_sync, request, insight_id, status, snooze_days, user_note
    )


@router.get("/api/insights/settings")
def api_insights_settings_get(request: Request) -> Any:
    """Текущие настройки проактивных авто-инсайтов."""
    fresh_state = _fresh_state(request)
    try:
        fresh_state.init_db()
        return fresh_state.proactive.get_settings()
    finally:
        fresh_state.close()


def _update_insights_settings_sync(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    """Синхронная часть обновления настроек инсайтов (worker-поток)."""
    fresh_state = _fresh_state(request)
    try:
        fresh_state.init_db()
        try:
            return fresh_state.proactive.configure_settings(
                preset=body.get("preset"),
                delivery_channels=body.get("delivery_channels"),
                enabled_triggers=body.get("enabled_triggers"),
                default_threshold=body.get("default_threshold"),
                max_per_day=body.get("max_per_day"),
                max_per_project_week=body.get("max_per_project_week"),
                cooldown_days=body.get("cooldown_days"),
                window_days=body.get("window_days"),
                onboarding_completed=body.get("onboarding_completed"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        fresh_state.close()


@router.post("/api/insights/settings")
async def api_insights_settings_post(
    request: Request,
) -> Any:
    """Обновление настроек проактивных авто-инсайтов (с CSRF-защитой)."""
    body = await _form_or_json(request)
    token = str(body.get("csrf_token")) if body.get("csrf_token") else None
    if not verify_csrf_token(request, token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

    return await anyio.to_thread.run_sync(_update_insights_settings_sync, request, body)
