"""YAML frontmatter parse/render for Markdown memory files.

Canonical file layout::

    ---
    id: character-elena
    type: character
    ...
    ---

    # Elena

    ## Description
    ...

``parse`` returns ``(frontmatter_dict, body)`` where *body* is the verbatim
text after the closing ``---`` line. ``render`` is its exact inverse, so
round-trips are stable.
"""
from __future__ import annotations

import yaml


class FrontmatterError(ValueError):
    """Raised when frontmatter is present but malformed."""


def parse(text: str) -> tuple[dict, str]:
    """Split a document into (frontmatter, body). Missing frontmatter -> ({}, text)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not (text.startswith("---\n") or text == "---"):
        return {}, text

    lines = text.split("\n")  # lines[0] == '---'
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            raw = "\n".join(lines[1:i])
            body = "\n".join(lines[i + 1:])  # verbatim: round-trips exactly
            try:
                fm = yaml.safe_load(raw) if raw.strip() else {}
            except yaml.YAMLError as exc:
                raise FrontmatterError(f"Invalid YAML frontmatter: {exc}") from exc
            if fm is None:
                fm = {}
            if not isinstance(fm, dict):
                raise FrontmatterError("Frontmatter must be a YAML mapping")
            return fm, body

    raise FrontmatterError("Unterminated frontmatter (no closing '---' line)")


def render(frontmatter: dict, body: str) -> str:
    """Render frontmatter + body in canonical form."""
    if not frontmatter:
        return body
    dumped = yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True, default_flow_style=False)
    if not dumped.endswith("\n"):
        dumped += "\n"
    return f"---\n{dumped}---\n{body}"


def update_frontmatter(text: str, updates: dict | None = None,
                       remove_keys: list[str] | None = None) -> str:
    """Apply field-level updates to a document's frontmatter, preserving the body."""
    fm, body = parse(text)
    for key in remove_keys or []:
        fm.pop(key, None)
    for key, value in (updates or {}).items():
        fm[key] = value
    return render(fm, body)