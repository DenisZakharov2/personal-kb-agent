"""Проверка синхронности реестра MCP-инструментов с AGENTS.md, SKILL.md и .cursorrules."""

from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DOC_FILES = ("AGENTS.md", "SKILL.md", ".cursorrules")
TOOL_TOKEN_RE = re.compile(r"`(kb_[a-z0-9_]+)`")


def _load_registered_tools() -> set[str]:
    import kb_agent.agents.mcp_server  # noqa: F401
    from kb_agent.agents.mcp.registry import REGISTRY

    return set(REGISTRY().keys())


def main() -> int:
    registered = _load_registered_tools()
    if not registered:
        print("ERROR: MCP REGISTRY is empty", file=sys.stderr)
        return 1

    errors: list[str] = []
    for rel in DOC_FILES:
        path = ROOT / rel
        if not path.exists():
            errors.append(f"Missing doc file: {rel}")
            continue
        found = set(TOOL_TOKEN_RE.findall(path.read_text(encoding="utf-8")))
        missing = sorted(registered - found)
        unknown = sorted(found - registered)
        if missing:
            errors.append(f"{rel}: missing MCP tools ({len(missing)}): {', '.join(missing)}")
        if unknown:
            errors.append(f"{rel}: unknown MCP tools ({len(unknown)}): {', '.join(unknown)}")

    if errors:
        for line in errors:
            print(f"FAIL: {line}", file=sys.stderr)
        return 1

    print(f"OK: all {len(registered)} MCP tools documented in {', '.join(DOC_FILES)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
