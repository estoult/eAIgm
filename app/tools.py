"""GM tool registry: validated operations over campaign memory, skills, and images.

The model never touches files or the database directly. Every operation goes
through this registry, which validates arguments, confines paths to the
campaign directory, records authorship (``gm``) and turn id, and returns
compact, bounded results the model can reason over.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import frontmatter as fm_mod
from .memory_files import (FileConflictError, MemoryError, PathSafetyError,
                           slugify)
from .providers.images import ImageUnavailableError

MAX_RESULT_CHARS = 24000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _truncate(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…[truncated]"


class ToolError(Exception):
    """Invalid or rejected tool arguments."""


def _require(args: dict, *keys: str) -> None:
    for key in keys:
        value = args.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ToolError(f"missing required argument: {key}")


def _as_dict(args: dict, key: str) -> dict:
    value = args.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ToolError(f"{key} must be an object")
    return value


def _as_list(args: dict, key: str) -> list:
    value = args.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise ToolError(f"{key} must be a list")
    return value


def _as_int(args: dict, key: str, default: int) -> int:
    value = args.get(key)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be an integer")


def _as_bool(args: dict, key: str) -> bool:
    value = args.get(key)
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


# ---------------------------------------------------------------------------
# Tool schemas (OpenAI function-calling format)
# ---------------------------------------------------------------------------

TOOLS: list[dict] = [
    {"type": "function", "function": {
        "name": "list_memory_files",
        "description": "List campaign memory files and directories. Omit 'directory' for the campaign root.",
        "parameters": {"type": "object", "properties": {
            "directory": {"type": "string", "description": "e.g. 'Characters' or 'Places/inn'. Omit for root."},
        }, "required": []}}},
    {"type": "function", "function": {
        "name": "read_memory_file",
        "description": "Read a memory file in full. The response includes its current HASH — reuse it as expected_hash on the next update to avoid conflicting writes.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Relative path, e.g. 'Characters/elena.md'."},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "search_memory_files",
        "description": "Keyword search across memory files (title, tags, body). Search before creating a new file to avoid duplicates. Archived files are excluded unless include_archived is true.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"},
            "directory": {"type": "string"},
            "limit": {"type": "integer"},
            "include_archived": {"type": "boolean"},
        }, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "create_memory_file",
        "description": "Create a new memory file (Markdown). Give entity files a stable frontmatter 'id' and 'type' (character, place, item, quest, world, skill, ...). Links between files use [[id]] or [[path]]. Fails if the file exists — update it instead.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "e.g. 'Characters/elena.md'."},
            "content": {"type": "string", "description": "Markdown body (frontmatter optional; prefer the frontmatter argument)."},
            "frontmatter": {"type": "object", "description": "Optional metadata: id, type, name, tags, aliases, ..."},
        }, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "update_memory_file",
        "description": "Update a memory file. Modes: 'replace' (full new content — only when a rewrite is truly needed), 'append' (add text at the end), 'replace_section' (replace the body under a heading; the heading itself is kept). Prefer targeted modes so unrelated history survives. Pass expected_hash from your last read to detect concurrent edits.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "mode": {"type": "string", "enum": ["replace", "append", "replace_section"]},
            "section_heading": {"type": "string", "description": "Required for replace_section, e.g. '## Current State'."},
            "expected_hash": {"type": "string"},
        }, "required": ["path", "content"]}}},
    {"type": "function", "function": {
        "name": "move_memory_file",
        "description": "Rename/move a memory file. Path-based [[links]] in other files are rewritten automatically; [[id]] links are unaffected. Version history follows the file.",
        "parameters": {"type": "object", "properties": {
            "from_path": {"type": "string"},
            "to_path": {"type": "string"},
        }, "required": ["from_path", "to_path"]}}},
    {"type": "function", "function": {
        "name": "archive_memory_file",
        "description": "Move a file to Archive/ (reversible, keeps references and history). Preferred over deletion for obsolete entities.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "delete_memory_file",
        "description": "Permanently delete a file (requires confirm=true; versions remain recoverable from history). Prefer archive_memory_file.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "confirm": {"type": "boolean"},
        }, "required": ["path", "confirm"]}}},
    {"type": "function", "function": {
        "name": "set_frontmatter",
        "description": "Set or remove individual frontmatter fields on a file without touching the body — e.g. quest status, item owner/quantity, a place's image, or campaign.md's current_location.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "updates": {"type": "object", "description": "Field -> value."},
            "remove_keys": {"type": "array", "items": {"type": "string"}},
            "expected_hash": {"type": "string"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "list_skills",
        "description": "List the skill catalog (name, path, version, enabled state, description). Check it before creating a new skill — extending an existing skill is almost always better.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "load_skill",
        "description": "Read a skill's full instructions. The catalog only shows summaries; load a skill before relying on its details.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "Skill file path from the catalog."},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "create_skill",
        "description": "Create a reusable instruction skill for a recurring situation. Only when no existing skill covers the need. Skills carry version history and can be updated or archived later.",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string"},
            "description": {"type": "string", "description": "One line: when this skill applies."},
            "content": {"type": "string", "description": "Full Markdown instructions."},
            "tags": {"type": "array", "items": {"type": "string"}},
        }, "required": ["name", "description", "content"]}}},
    {"type": "function", "function": {
        "name": "update_skill",
        "description": "Update a skill (bumps its version; history is kept). Provide the new full instruction body in 'content', or just description/enabled changes.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "description": {"type": "string"},
            "enabled": {"type": "boolean"},
            "expected_hash": {"type": "string"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "archive_skill",
        "description": "Retire an obsolete skill (moves it to Archive/, reversible).",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"},
        }, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "generate_image",
        "description": "Request an illustration (only works if an image provider is configured). Use sparingly: first arrival at a significant location, a major revelation, an emotionally significant encounter. With purpose='location' and an entity_path, the image is linked into that place's frontmatter and persists for future visits.",
        "parameters": {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "Visual description of the scene."},
            "purpose": {"type": "string", "enum": ["location", "event", "character", "object"]},
            "entity_path": {"type": "string", "description": "Memory file this image belongs to (e.g. a place)."},
            "size": {"type": "string"},
        }, "required": ["prompt"]}}},
]

TOOL_NAMES = {t["function"]["name"] for t in TOOLS}


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class ToolExecutor:
    def __init__(self, campaign, image_provider, turn_id: int | None = None):
        self.campaign = campaign
        self.store = campaign.store
        self.db = campaign.db
        self.image = image_provider
        self.turn_id = turn_id

    async def execute(self, name: str, args: dict) -> tuple[str, bool]:
        if name not in TOOL_NAMES:
            return (f"Unknown tool: {name}. Available tools: {', '.join(sorted(TOOL_NAMES))}", False)
        handler = getattr(self, "_tool_" + name, None)
        if handler is None:
            return (f"Tool not implemented: {name}", False)
        try:
            result = await handler(args or {})
            if not isinstance(result, str):
                result = json.dumps(result, ensure_ascii=False)
            return (_truncate(result), True)
        except ToolError as exc:
            return (f"Error: {exc}", False)
        except FileConflictError as exc:
            return (f"Conflict: {exc}", False)
        except (MemoryError, PathSafetyError) as exc:
            return (f"Error: {exc}", False)
        except FileNotFoundError as exc:
            return (f"Error: {exc}", False)
        except ImageUnavailableError as exc:
            return (f"Image generation unavailable: {exc}", False)
        except Exception as exc:  # noqa: BLE001 — report, never crash the turn
            return (f"Internal error in {name}: {type(exc).__name__}: {exc}", False)

    # -- helpers ---------------------------------------------------------------

    def _path(self, args: dict, key: str = "path", must_exist: bool = True) -> str:
        _require(args, key)
        value = args[key]
        if not isinstance(value, str):
            raise ToolError(f"{key} must be a string")
        self.store.resolve(value, must_exist=must_exist)  # validates confinement
        return value.strip()

    def _stamp(self, text: str) -> str:
        """Add/refresh updated_at when the document carries frontmatter."""
        fm, body = fm_mod.parse(text)
        if not fm:
            return text
        fm["updated_at"] = _now()
        return fm_mod.render(fm, body)

    def _is_skill(self, rel: str) -> bool:
        fr = self.store.read(rel)
        return str(fr.frontmatter.get("type", "")).lower() == "skill" or rel.startswith("Skills/")

    # -- memory tools ------------------------------------------------------------

    async def _tool_list_memory_files(self, args: dict) -> str:
        directory = args.get("directory")
        entries = self.store.list_files(directory if isinstance(directory, str) and directory.strip() else None)
        if not entries:
            return f"(empty{': ' + directory if directory else ''})"
        lines = [f"- {e['path']}{'/' if e['type'] == 'dir' else ''}"
                 + (f" ({e['size']} bytes)" if e["type"] == "file" else "")
                 for e in entries]
        return "\n".join(lines)

    async def _tool_read_memory_file(self, args: dict) -> str:
        path = self._path(args)
        fr = self.store.read(path)
        return (f"FILE: {fr.path}\nHASH: {fr.hash}\n---\n{fr.content}")

    async def _tool_search_memory_files(self, args: dict) -> str:
        _require(args, "query")
        query = args["query"]
        if not isinstance(query, str):
            raise ToolError("query must be a string")
        directory = args.get("directory")
        results = self.store.search(
            query,
            directory=directory if isinstance(directory, str) and directory.strip() else None,
            limit=max(1, min(_as_int(args, "limit", 8), 20)),
            include_archived=_as_bool(args, "include_archived"),
        )
        if not results:
            return f"No matches for {query!r}."
        return "\n".join(json.dumps(r, ensure_ascii=False) for r in results)

    async def _tool_create_memory_file(self, args: dict) -> str:
        path = self._path(args, must_exist=False)
        _require(args, "content")
        content = args["content"]
        if not isinstance(content, str):
            raise ToolError("content must be a string")
        fm_args = args.get("frontmatter")
        if fm_args is not None and not isinstance(fm_args, dict):
            raise ToolError("frontmatter must be an object")
        if fm_args:
            fm_args = dict(fm_args)
            parsed_fm, _ = fm_mod.parse(content)
            fm_args.setdefault("created_at", _now())
            fm_args["updated_at"] = _now()
            if "id" not in fm_args and "id" not in parsed_fm:
                fm_args["id"] = slugify(Path(path).stem)
        fr = self.store.create(path, content, author="gm", frontmatter=fm_args,
                               turn_id=self.turn_id)
        return f"Created {fr.path} ({fr.size} bytes). Hash: {fr.hash}"

    async def _tool_update_memory_file(self, args: dict) -> str:
        path = self._path(args)
        _require(args, "content")
        content = args["content"]
        if not isinstance(content, str):
            raise ToolError("content must be a string")
        mode = (args.get("mode") or "replace").strip().lower()
        expected = args.get("expected_hash")
        if mode == "append":
            fr = self.store.append(path, content, author="gm",
                                   expected_hash=expected, turn_id=self.turn_id)
        elif mode == "replace_section":
            _require(args, "section_heading")
            heading = args["section_heading"]
            if not isinstance(heading, str):
                raise ToolError("section_heading must be a string")
            fr = self.store.replace_section(path, heading, content, author="gm",
                                            expected_hash=expected, turn_id=self.turn_id)
        elif mode == "replace":
            # Safety: never silently drop existing frontmatter.
            original = self.store.read(path)
            if original.frontmatter and not fm_mod.parse(content)[0]:
                ofm = dict(original.frontmatter)
                ofm["updated_at"] = _now()
                content = fm_mod.render(ofm, content if content.startswith("\n") else "\n" + content)
            else:
                content = self._stamp(content)
            fr = self.store.write(path, content, author="gm",
                                  expected_hash=expected, turn_id=self.turn_id)
        else:
            raise ToolError(f"unknown mode: {mode}")
        return (f"Updated {fr.path} ({fr.size} bytes). "
                f"Current hash: {fr.hash} — use it as expected_hash for the next update.")

    async def _tool_move_memory_file(self, args: dict) -> str:
        _require(args, "from_path", "to_path")
        old = self._path(args, "from_path")
        new = self._path(args, "to_path", must_exist=False)
        fr = self.store.move(old, new, author="gm", turn_id=self.turn_id)
        return (f"Moved to {fr.path}. Path-based [[links]] were updated; "
                f"[[id]] links are unaffected.")

    async def _tool_archive_memory_file(self, args: dict) -> str:
        path = self._path(args)
        fr = self.store.archive(path, author="gm", turn_id=self.turn_id)
        return f"Archived to {fr.path} (recoverable from Archive/ or version history)."

    async def _tool_delete_memory_file(self, args: dict) -> str:
        path = self._path(args)
        if not _as_bool(args, "confirm"):
            raise ToolError("deletion requires confirm=true; prefer archive_memory_file")
        self.store.delete(path, confirm=True, author="gm", turn_id=self.turn_id)
        return f"Deleted {path}. Previous versions remain recoverable from history."

    async def _tool_set_frontmatter(self, args: dict) -> str:
        path = self._path(args)
        updates = _as_dict(args, "updates")
        remove_keys = _as_list(args, "remove_keys")
        if not updates and not remove_keys:
            raise ToolError("provide 'updates' and/or 'remove_keys'")
        current = self.store.read(path)
        if current.frontmatter or updates:
            updates = dict(updates)
            updates["updated_at"] = _now()
        new_text = fm_mod.update_frontmatter(current.content, updates, remove_keys)
        fr = self.store.write(path, new_text, author="gm",
                              expected_hash=args.get("expected_hash"),
                              op="frontmatter", turn_id=self.turn_id)
        shown = {k: fr.frontmatter.get(k) for k in list(updates)[:8]}
        return f"Updated frontmatter of {fr.path}: {json.dumps(shown, ensure_ascii=False)}\nHash: {fr.hash}"

    # -- skill tools ---------------------------------------------------------------

    async def _tool_list_skills(self, args: dict) -> str:
        try:
            entries = self.store.list_files("Skills")
        except (MemoryError, FileNotFoundError):
            return "(no skills yet)"
        lines = []
        for e in entries:
            if e["type"] != "file":
                continue
            try:
                fr = self.store.read(e["path"])
            except Exception:
                continue
            fm = fr.frontmatter
            if str(fm.get("type", "")).lower() != "skill" and not e["path"].startswith("Skills/"):
                continue
            enabled = fm.get("enabled", True)
            lines.append(f"- {e['path']} | {fm.get('name', e['name'])} | v{fm.get('version', 1)} | "
                         f"{'enabled' if enabled else 'DISABLED'} | {fm.get('description', '')}")
        return "\n".join(lines) if lines else "(no skills yet)"

    async def _tool_load_skill(self, args: dict) -> str:
        path = self._path(args)
        if not self._is_skill(path):
            raise ToolError(f"{path} is not a skill file")
        fr = self.store.read(path)
        fm = fr.frontmatter
        return (f"SKILL: {fm.get('name', fr.path)} (v{fm.get('version', 1)}, "
                f"{'enabled' if fm.get('enabled', True) else 'disabled'})\n---\n{fr.content}")

    async def _tool_create_skill(self, args: dict) -> str:
        _require(args, "name", "description", "content")
        name = args["name"].strip()
        description = args["description"].strip()
        content = args["content"]
        if not isinstance(content, str) or not content.strip():
            raise ToolError("content must be a non-empty string")
        slug = slugify(name)
        path = f"Skills/{slug}.md"
        if self.store.exists(path):
            raise ToolError(
                f"A skill named '{name}' already exists at {path}. "
                f"Use update_skill to extend it — avoid skill proliferation.")
        if not content.lstrip().startswith("#"):
            content = f"# {name}\n\n{content}"
        tags = [str(t) for t in _as_list(args, "tags")]
        fm = {"id": f"skill-{slug}", "type": "skill", "name": name,
              "description": description, "tags": tags, "enabled": True, "version": 1,
              "created_at": _now(), "updated_at": _now()}
        fr = self.store.create(path, content, author="gm", frontmatter=fm, turn_id=self.turn_id)
        return f"Created skill {fr.path} (v1). Hash: {fr.hash}"

    async def _tool_update_skill(self, args: dict) -> str:
        path = self._path(args)
        if not self._is_skill(path):
            raise ToolError(f"{path} is not a skill file")
        current = self.store.read(path)
        fm = dict(current.frontmatter)
        content = args.get("content")
        if content is not None:
            if not isinstance(content, str) or not content.strip():
                raise ToolError("content must be a non-empty string")
            if not content.lstrip().startswith("#"):
                content = f"# {fm.get('name', 'Skill')}\n\n{content}"
        description = args.get("description")
        if description is not None:
            fm["description"] = str(description).strip()
        if "enabled" in args and args["enabled"] is not None:
            fm["enabled"] = _as_bool(args, "enabled")
        try:
            fm["version"] = int(fm.get("version", 1)) + 1
        except (TypeError, ValueError):
            fm["version"] = 2
        fm["updated_at"] = _now()
        new_text = fm_mod.render(fm, content if content is not None else current.body)
        fr = self.store.write(path, new_text, author="gm",
                              expected_hash=args.get("expected_hash"),
                              op="skill-update", turn_id=self.turn_id)
        return f"Updated skill {fr.path} to v{fm['version']}. Hash: {fr.hash}"

    async def _tool_archive_skill(self, args: dict) -> str:
        path = self._path(args)
        if not self._is_skill(path):
            raise ToolError(f"{path} is not a skill file")
        fr = self.store.archive(path, author="gm", turn_id=self.turn_id)
        return f"Skill archived to {fr.path} (reversible)."

    # -- image tool ------------------------------------------------------------------

    async def _tool_generate_image(self, args: dict) -> str:
        _require(args, "prompt")
        prompt = args["prompt"]
        if not isinstance(prompt, str) or not prompt.strip():
            raise ToolError("prompt must be a non-empty string")
        provider = self.image
        if provider is None or not getattr(provider, "available", False):
            raise ImageUnavailableError(
                "no image provider is configured. Continue the scene without an illustration; "
                "do not mention this to the player.")
        purpose = (args.get("purpose") or "event").strip().lower()
        if purpose not in ("location", "event", "character", "object"):
            raise ToolError("purpose must be one of: location, event, character, object")
        size = args.get("size") if isinstance(args.get("size"), str) else None
        entity_path = args.get("entity_path") if isinstance(args.get("entity_path"), str) else None

        data = await provider.generate(prompt.strip(), size)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        name = f"gen-{stamp}-{slugify(prompt[:40])}.png"
        images_dir = self.campaign.path / "images"
        images_dir.mkdir(exist_ok=True)
        candidate = images_dir / name
        counter = 1
        while candidate.exists():
            candidate = images_dir / f"gen-{stamp}-{counter}-{slugify(prompt[:30])}.png"
            counter += 1
        candidate.write_bytes(data)
        rel = f"images/{candidate.name}"
        self.db.add_image(rel, prompt.strip(), purpose, entity_path,
                          getattr(provider, "name", "unknown"),
                          getattr(provider, "model", ""), self.turn_id)
        note = ""
        if entity_path and purpose == "location" and self.store.exists(entity_path):
            self.store.set_frontmatter(entity_path, updates={"image": rel},
                                       author="gm", turn_id=self.turn_id)
            note = f" Linked into {entity_path} frontmatter (persists for future visits)."
        return f"Illustration saved to {rel}.{note} Refer to it naturally in the narrative if appropriate."