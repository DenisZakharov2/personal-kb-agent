"""Граф знаний: экспорт и соседи заметок (P3).

Строится из канонических данных StateManager: заметки, связи note_links
и сущности note_entities. Экспорт в JSON (для инструментов) и в Obsidian
Markdown с wikilinks (для Graph view).
"""

from __future__ import annotations

import json
from pathlib import Path

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.graph")


def build_graph(state: StateManager, *, include_private: bool = True) -> dict:
    """Полный граф: узлы заметок и сущностей, рёбра связей и упоминаний."""
    notes = state.list_notes_by_period(
        include_archived=False, include_private=include_private, limit=5000
    )
    note_ids = {str(n["note_id"]) for n in notes}
    nodes: list[dict] = [
        {
            "id": str(n["note_id"]),
            "type": "note",
            "title": n.get("title") or "Без названия",
            "topic": n.get("topic") or "",
            "tags": [t.strip() for t in str(n.get("tags") or "").split(",") if t.strip()],
        }
        for n in notes
    ]
    edges: list[dict] = []
    conn = state.connect()
    for row in conn.execute(
        "SELECT source_note_id, target_note_id, link_type FROM note_links"
    ).fetchall():
        if row["source_note_id"] in note_ids and row["target_note_id"] in note_ids:
            edges.append(
                {
                    "source": row["source_note_id"],
                    "target": row["target_note_id"],
                    "type": row["link_type"],
                }
            )
    entity_rows = conn.execute(
        """
        SELECT e.name, e.type, ne.note_id
        FROM note_entities ne JOIN entities e ON e.id = ne.entity_id
        ORDER BY e.name, ne.note_id
        """
    ).fetchall()
    seen_entities: set[str] = set()
    for row in entity_rows:
        if row["note_id"] not in note_ids:
            continue
        entity_id = f"entity:{row['name']}"
        if entity_id not in seen_entities:
            seen_entities.add(entity_id)
            nodes.append(
                {"id": entity_id, "type": "entity", "name": row["name"], "entity_type": row["type"]}
            )
        edges.append({"source": entity_id, "target": row["note_id"], "type": "mentions"})
    return {"nodes": nodes, "edges": edges}


def graph_neighbors(
    state: StateManager,
    note_id: str,
    *,
    depth: int = 1,
    max_neighbors: int = 50,
    include_private: bool = True,
) -> list[dict]:
    """Соседи заметки по BFS до глубины depth (связи + общие сущности)."""
    depth = max(1, min(int(depth), 3))
    conn = state.connect()

    def direct_neighbors(current: str) -> list[tuple[str, str]]:
        result: list[tuple[str, str]] = []
        for row in conn.execute(
            """
            SELECT source_note_id, target_note_id, link_type FROM note_links
            WHERE source_note_id = ? OR target_note_id = ?
            """,
            (current, current),
        ).fetchall():
            other = (
                row["target_note_id"] if row["source_note_id"] == current else row["source_note_id"]
            )
            result.append((str(other), str(row["link_type"])))
        for row in conn.execute(
            """
            SELECT e.name, ne2.note_id AS other_id
            FROM note_entities ne
            JOIN entities e ON e.id = ne.entity_id
            JOIN note_entities ne2 ON ne2.entity_id = ne.entity_id
            WHERE ne.note_id = ? AND ne2.note_id != ?
            """,
            (current, current),
        ).fetchall():
            result.append((str(row["other_id"]), f"shared_entity:{row['name']}"))
        return result

    visited: dict[str, tuple[int, str]] = {}
    frontier = [note_id]
    def _is_visible(nid: str) -> bool:
        note = state.get_note(nid)
        if note is None or note.get("is_archived"):
            return False
        if not include_private and note.get("is_private"):
            return False
        return True

    for level in range(1, depth + 1):
        next_frontier: list[str] = []
        for current in frontier:
            for other, relation in direct_neighbors(current):
                if other == note_id or other in visited or not _is_visible(other):
                    continue
                visited[other] = (level, relation)
                next_frontier.append(other)
        frontier = next_frontier
        if not frontier or len(visited) >= max_neighbors:
            break
    neighbors: list[dict] = []
    for other, (level, relation) in sorted(visited.items(), key=lambda kv: (kv[1][0], kv[0])):
        note = state.get_note(other)
        neighbors.append(
            {
                "note_id": other,
                "title": (note or {}).get("title") or "Без названия",
                "relation": relation,
                "depth": level,
            }
        )
        if len(neighbors) >= max_neighbors:
            break
    return neighbors


def write_graph_export(
    state: StateManager,
    vault_path: Path,
    output_format: str,
    *,
    include_private: bool = True,
) -> Path:
    """Записывает экспорт графа в vault: graph.json или Graph.md (Obsidian)."""
    if output_format not in ("json", "obsidian"):
        raise ValueError(f"Неизвестный формат экспорта графа: {output_format!r}")
    graph = build_graph(state, include_private=include_private)
    export_dir = Path(vault_path) / "Graph"
    export_dir.mkdir(parents=True, exist_ok=True)
    if output_format == "json":
        target = export_dir / "graph.json"
        target.write_text(json.dumps(graph, ensure_ascii=False, indent=2), encoding="utf-8")
        return target
    titles = {n["id"]: n.get("title", n["id"]) for n in graph["nodes"] if n["type"] == "note"}
    lines = ["# Граф знаний (экспорт)", ""]
    outgoing: dict[str, list[dict]] = {}
    for edge in graph["edges"]:
        outgoing.setdefault(edge["source"], []).append(edge)
    for node in graph["nodes"]:
        label = node.get("title") or node.get("name") or node["id"]
        lines.append(f"## {label} (`{node['id']}`)")
        for edge in outgoing.get(node["id"], []):
            target_id = edge["target"]
            target_label = titles.get(target_id, target_id)
            lines.append(f"- {edge['type']}: [[{target_id}|{target_label}]]")
        lines.append("")
    target = export_dir / "Graph.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    logger.info("Экспорт графа записан: %s", target)
    return target
