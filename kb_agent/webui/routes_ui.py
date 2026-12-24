"""UI маршруты Web UI (Трек D2) — HTML страницы с серверным рендером.

- GET / — главная со списком заметок и поиском
- GET /notes/{note_id} — страница заметки с Markdown, связями, виджетом оценки
- GET /pending — страница ожидающих подтверждений
- GET /insights — страница проактивных авто-инсайтов
"""

from __future__ import annotations

import html
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

from kb_agent.storage.state import StateManager
from kb_agent.webui.security import generate_csrf_token

router = APIRouter()


def _fresh_state(request: Request) -> StateManager:
    """Новый StateManager на запрос (db_path из состояния приложения)."""
    db_path = request.app.state.kb_db_path
    return StateManager(Path(db_path))


def _csrf_value(request: Request) -> str:
    """Возвращает существующий CSRF-cookie или генерирует новый токен."""
    return request.cookies.get("csrf_token") or generate_csrf_token()


def _set_csrf_cookie(response: Any, token: str) -> None:
    """Единая политика CSRF-cookie для всех страниц (samesite=lax)."""
    response.set_cookie("csrf_token", token, samesite="lax", httponly=False)


def _render_page(title: str, body: str, csrf_token: str | None = None) -> str:
    """Базовый HTML-шаблон без внешних зависимостей."""
    return f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>kb-agent — {html.escape(title)}</title>
<meta name="csrf-token" content="{html.escape(csrf_token or "")}">
<style>
body{{font-family:system-ui,sans-serif;max-width:900px;margin:2em auto;padding:0 1em;line-height:1.6}}
h1,h2{{border-bottom:1px solid #eee;padding-bottom:0.5em}}
form{{margin:1em 0}}
input[type=text]{{padding:0.4em;width:60%;box-sizing:border-box}}
button{{padding:0.4em 1em;background:#0066cc;color:#fff;border:none;border-radius:4px;cursor:pointer}}
button:hover{{background:#0055aa}}
ul.list{{list-style:none;padding:0}}
ul.list li{{margin:0.5em 0;padding:0.5em;border:1px solid #ddd;border-radius:4px}}
.note-content{{white-space:pre-wrap;background:#f8f8f8;padding:1em;border-radius:4px;margin:1em 0}}
.feedback-widget{{margin-top:1em;padding:1em;background:#f0f0f0;border-radius:4px}}
.feedback-widget button{{margin-right:0.5em}}
.pending-item{{border:1px solid #ddd;padding:1em;margin:0.5em 0;border-radius:4px}}
.pending-item pre{{background:#f8f8f8;padding:0.5em;overflow-x:auto}}
button.approve{{background:#28a745}}
button.reject{{background:#dc3545}}
button.approve:hover{{background:#218838}}
button.reject:hover{{background:#c82333}}
a{{color:#0066cc;text-decoration:none}}
a:hover{{text-decoration:underline}}
</style></head>
<body>
<h1>{html.escape(title)}</h1>
{body}
</body></html>"""


# ------------------------------------------------------------------ index


@router.get("/", response_class=HTMLResponse)
def index(request: Request, q: str = Query(default="")) -> Any:
    """Главная страница со списком заметок и поиском."""
    state_obj = _fresh_state(request)
    insights_badge = ""
    try:
        if q.strip():
            notes = state_obj.search(q, limit=20, include_private=False)
        else:
            notes = state_obj.list_notes_by_period(
                include_archived=False, include_private=False, limit=20
            )
        p_settings = state_obj.proactive.get_settings()
        if p_settings["enabled"] and "webui" in p_settings["delivery_channels"]:
            unread_cnt = len(
                state_obj.proactive.list_unread_insights(limit=20, include_private=False)
            )
            insights_badge = f' · <a href="/insights"><strong>Инсайты ({unread_cnt})</strong></a>'
    finally:
        state_obj.close()

    items = "\n".join(
        "<li class='note-item'>"
        f"<a href='/notes/{html.escape(quote(str(n.get('note_id') or ''), safe=''))}'>"
        f"{html.escape(str(n.get('title') or 'Без названия'))}</a> "
        f"<small>{html.escape(str(n.get('topic') or ''))} · "
        f"{html.escape(str(n.get('created_at') or '')[:10])}</small></li>"
        for n in notes
    )
    body = f"""
<form method="get" action="/">
<input name="q" value="{html.escape(q)}" placeholder="Поиск по заметкам" size="40">
<button type="submit">Найти</button>
</form>
<ul class="list">{items or "<li>Заметок не найдено</li>"}</ul>
<p><small>API: <a href="/api/health">/api/health</a> ·
<a href="/api/search?q=test">/api/search</a> ·
<a href="/pending">Ожидающие подтверждения</a>{insights_badge}</small></p>
"""
    return HTMLResponse(_render_page("База знаний", body))


# ------------------------------------------------------------------ note page


@router.get("/notes/{note_id}", response_class=HTMLResponse)
def note_page(request: Request, note_id: str) -> Any:
    """HTML-страница заметки с Markdown-рендером, связями, виджетом оценки."""
    state_obj = _fresh_state(request)
    try:
        note = state_obj.get_note(note_id)
    finally:
        state_obj.close()
    if note is None or note.get("is_private"):
        raise HTTPException(status_code=404, detail="note not found")

    title = note.get("title") or "Без названия"
    content = note.get("content") or note.get("raw_content") or ""
    # Простой рендер Markdown-заголовков и ссылок: сначала экранируем HTML,
    # затем безопасно заменяем переводы строк и начальный заголовок на теги.
    escaped = html.escape(content)
    if escaped.startswith("# "):
        # Первая строка — заголовок (<h2>, закрытый, без <br> внутри),
        # остальные строки — тело с <br>.
        first_line, _, rest = escaped.partition("\n")
        rendered = "<h2>" + first_line[2:] + "</h2>"
        if rest:
            rendered += "\n" + rest.replace("\n", "<br>")
    else:
        rendered = escaped.replace("\n", "<br>")

    links = note.get("links", [])
    links_html = ""
    if links:
        links_items = "\n".join(
            f"<li><a href='/notes/{html.escape(quote(str(l.get('target_note_id') or ''), safe=''))}'>"
            f"{html.escape(str(l.get('target_note_id') or ''))}</a> "
            f"<span style='color:#666'>({html.escape(str(l.get('link_type') or ''))})</span></li>"
            for l in links
        )
        links_html = f"<h3>Связи</h3><ul>{links_items}</ul>"

    csrf = _csrf_value(request)
    note_action = html.escape(quote(note_id, safe=""))
    body = f"""
<div class="note-content">{rendered}</div>
{links_html}
<div class="feedback-widget">
<h3>Оценка заметки (1-5)</h3>
<form method="post" action="/api/notes/{note_action}/feedback">
<input type="hidden" name="csrf_token" value="{html.escape(csrf)}">
<button type="submit" name="score" value="1">1</button>
<button type="submit" name="score" value="2">2</button>
<button type="submit" name="score" value="3">3</button>
<button type="submit" name="score" value="4">4</button>
<button type="submit" name="score" value="5">5</button>
<label>Комментарий: <input name="comment" size="40"></label>
</form>
</div>
<p><a href="/">← Назад к списку</a></p>
"""
    resp = HTMLResponse(_render_page(title, body, csrf_token=csrf))
    _set_csrf_cookie(resp, csrf)
    return resp


# ------------------------------------------------------------------ pending page


@router.get("/pending", response_class=HTMLResponse)
def pending_page(request: Request) -> Any:
    """Страница ожидающих подтверждений (pending_changes)."""
    state_obj = _fresh_state(request)
    try:
        rows = (
            state_obj.db.connect()
            .execute(
                """
            SELECT change_id, action, entity_type, entity_id, parameters,
                   status, created_at, diff, reject_reason, revision
            FROM pending_changes
            WHERE status = 'pending'
            ORDER BY created_at DESC
            """
            )
            .fetchall()
        )
    finally:
        state_obj.close()

    csrf = _csrf_value(request)
    csrf_esc = html.escape(csrf)
    items = "\n".join(
        f"<div class='pending-item'>"
        f"<strong>{html.escape(str(r['change_id'])[:8])}</strong> "
        f"{html.escape(str(r['action']))} "
        f"{html.escape(str(r['entity_type']))}:{html.escape(str(r['entity_id']))}"
        f"<br><small>{html.escape(str(r['created_at']))}</small>"
        f"<pre>{html.escape(str(r['diff'] or ''))[:500]}</pre>"
        f"<form method='post' action='/api/pending/{html.escape(quote(str(r['change_id']), safe=''))}/approve' "
        f"style='display:inline'>"
        f"<input type='hidden' name='csrf_token' value='{csrf_esc}'>"
        f"<input type='hidden' name='revision' value='{html.escape(str(r['revision'] or 0))}'>"
        f"<button class='approve' type='submit'>Approve</button>"
        f"</form>"
        f"<form method='post' action='/api/pending/{html.escape(quote(str(r['change_id']), safe=''))}/reject' "
        f"style='display:inline'>"
        f"<input type='hidden' name='csrf_token' value='{csrf_esc}'>"
        f"<input type='hidden' name='revision' value='{html.escape(str(r['revision'] or 0))}'>"
        f"<button class='reject' type='submit'>Reject</button>"
        f"</form>"
        f"</div>"
        for r in rows
    )
    body = f"""
<h2>Ожидающие подтверждения</h2>
{items or "<p>Нет ожидающих подтверждений.</p>"}
<p><a href="/">← Назад к списку</a></p>
"""
    resp = HTMLResponse(_render_page("Pending Confirmations", body, csrf_token=csrf))
    _set_csrf_cookie(resp, csrf)
    return resp


# -------------------------------------------------------------- insights page


@router.get("/insights", response_class=HTMLResponse)
def insights_page(request: Request) -> Any:
    """Страница проактивных авто-инсайтов и настроек (v0.7.0)."""
    import secrets

    nonce = secrets.token_urlsafe(16)
    request.state.csp_nonce = nonce
    csrf_token = _csrf_value(request)
    state_obj = _fresh_state(request)
    try:
        state_obj.init_db()
        settings = state_obj.proactive.get_settings()
        items = (
            state_obj.proactive.list_unread_insights(limit=20, include_private=False)
            if settings["enabled"]
            else []
        )
    finally:
        state_obj.close()

    cards: list[str] = []
    for it in items:
        iid = html.escape(str(it["insight_id"]))
        sev = html.escape(str(it["severity"]).upper())
        pt = html.escape(str(it["project_title"]))
        ttl = html.escape(str(it["title"]))
        stmt = html.escape(str(it["statement"]))
        imp = html.escape(str(it["project_impact"]))
        act = html.escape(str(it["recommended_action"]))
        cards.append(
            "<div class='pending-item'>"
            f"<h3>[{sev}] {pt}: {ttl}</h3>"
            f"<p>{stmt}</p>"
            f"<p><strong>Влияние:</strong> {imp}</p>"
            f"<p><strong>Шаг:</strong> {act}</p>"
            "<div class='feedback-widget'>"
            f"<button data-insight-id='{iid}' data-status='useful'>Полезно</button>"
            f"<button data-insight-id='{iid}' data-status='already_known'>Уже знаю</button>"
            f"<button class='reject' data-insight-id='{iid}' data-status='irrelevant'>Неактуально</button>"
            f"<button data-insight-id='{iid}' data-status='snoozed'>Отложить на 7 дней</button>"
            "</div></div>"
        )

    cards_html = "\n".join(cards) if cards else "<p>Непрочитанных инсайтов пока нет.</p>"
    preset = html.escape(str(settings["preset"]))
    body = f"""
<p><a href="/">← К заметкам</a> · Текущий пресет: <strong>{preset}</strong></p>
<h2>Проактивные инсайты по проектам</h2>
{cards_html}
<script nonce="{nonce}">
document.addEventListener('DOMContentLoaded', function () {{
  document.querySelectorAll('button[data-insight-id]').forEach(function (button) {{
    button.addEventListener('click', function () {{
      const id = this.getAttribute('data-insight-id');
      const status = this.getAttribute('data-status');
      const token = document.querySelector('meta[name="csrf-token"]').content;
      fetch('/api/insights/' + encodeURIComponent(id) + '/ack', {{
        method: 'POST',
        headers: {{'Content-Type': 'application/json', 'X-CSRF-Token': token}},
        body: JSON.stringify({{status: status, snooze_days: 7}})
      }}).then(function (r) {{ if (r.ok) location.reload(); }});
    }});
  }});
}});
</script>
"""
    resp = HTMLResponse(_render_page("Проактивные инсайты", body, csrf_token=csrf_token))
    _set_csrf_cookie(resp, csrf_token)
    return resp
