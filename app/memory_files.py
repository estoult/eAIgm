"""Markdown memory store — the authoritative campaign knowledge layer.

Every piece of persistent narrative knowledge is a real ``.md`` file under the
campaign directory. This module implements the controlled file API the GM and
the player use to read/modify those files:

* path confinement (no traversal, no absolute paths, no symlink escapes)
* atomic writes (temp file + ``os.replace``) with hash-based conflict detection
* version history + change log in the campaign database (restorable)
* keyword search over files (derived, stateless — always reflects file contents)
* ``[[wiki-links]]`` resolution and rewriting on move/rename

The store never touches anything outside the campaign root, and every mutation
is recorded so it can be audited and reversed.
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import frontmatter as fm_mod
from .database import CampaignDB, utcnow

EDITABLE_EXT = ".md"
LINK_RE = re.compile(r"\[\[([^\[\]|]+?)(?:\|[^\[\]]*?)?\]\]")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_STOPWORDS = {"the", "a", "an", "and", "or", "of", "to", "in", "on", "is", "it", "for", "with", "at", "by", "from"}


class MemoryError(ValueError):
    """Base class for memory-store errors."""


class PathSafetyError(MemoryError):
    """Raised when a path is unsafe or escapes the campaign directory."""


class FileConflictError(MemoryError):
    """Raised when the file changed since it was read (expected_hash mismatch)."""


class FileExistsError(MemoryError):
    pass


class SizeLimitError(MemoryError):
    """Raised when a write would push a campaign file over its char limit."""


# Per-type character budgets for campaign files. Entity files stay tight;
# lore and journal files may run longer. A file's frontmatter `max_chars`
# overrides its directory rule (the player can raise it in the UI).
DEFAULT_CHAR_LIMITS = {
    "Characters": 2000,
    "Places": 2000,
    "Items": 1500,
    "Quests": 2000,
    "World": 4000,
    "Journal": 4000,
    "Skills": 3000,
    "Memories/sessions": 6000,
}
DEFAULT_CHAR_LIMIT = 3000
CHAR_LIMIT_FLOOR = 200
CHAR_LIMIT_CEILING = 200000

SIZE_GUIDANCE = (
    "Sanitize the file, then retry: keep important facts as bare facts "
    "(drop the dialog context around them), consolidate duplicates, split the "
    "overflow into a companion file, or archive low-relevance details. "
    "Writes that keep the file at or under its limit always pass."
)


def char_limit(rel_path: str, frontmatter: dict | None = None) -> int | None:
    """Char budget for a campaign file: frontmatter override > dir rule > default.

    ``None`` for Archive/ (retired files are not capped).
    """
    p = rel_path.replace("\\", "/")
    if p.startswith("Archive/"):
        return None
    if frontmatter:
        try:
            v = int(frontmatter.get("max_chars"))
            if v > 0:
                return max(CHAR_LIMIT_FLOOR, min(v, CHAR_LIMIT_CEILING))
        except (TypeError, ValueError):
            pass
    best: tuple[str, int] | None = None
    for d, lim in DEFAULT_CHAR_LIMITS.items():
        if p.startswith(d + "/") and (best is None or len(d) > len(best[0])):
            best = (d, lim)
    return best[1] if best else DEFAULT_CHAR_LIMIT


@dataclass
class FileRead:
    path: str            # relative posix path, e.g. "Characters/elena.md"
    content: str         # full text including frontmatter
    frontmatter: dict
    body: str
    hash: str
    size: int
    mtime: float

    def summary(self, limit: int = 300) -> str:
        text = self.body.strip()
        return text if len(text) <= limit else text[:limit].rstrip() + "…"


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:60] or "untitled"


class MemoryStore:
    def __init__(self, root: str | Path, db: CampaignDB):
        self.root = Path(root).resolve()
        self.db = db
        if not self.root.exists():
            raise MemoryError(f"Campaign root does not exist: {self.root}")

    # ------------------------------------------------------------------ paths

    def resolve(self, rel_path: str, *, must_exist: bool = False,
                editable: bool = True) -> Path:
        """Validate a relative path and return its absolute location.

        Rejects empty paths, null bytes, absolute paths, ``..`` traversal and
        any path (including via symlinks) that resolves outside the campaign
        root. Editable operations are restricted to ``.md`` files.
        """
        if not isinstance(rel_path, str) or not rel_path.strip():
            raise PathSafetyError("Path must be a non-empty string")
        if "\x00" in rel_path:
            raise PathSafetyError("Path contains null bytes")
        p = rel_path.strip().replace("\\", "/")
        if p.startswith("/") or re.match(r"^[A-Za-z]:", p):
            raise PathSafetyError(f"Absolute paths are not allowed: {rel_path!r}")
        norm = posixpath.normpath(p)
        if norm == ".." or norm.startswith("../") or posixpath.isabs(norm):
            raise PathSafetyError(f"Path traversal is not allowed: {rel_path!r}")
        full = self.root / norm
        try:
            real = full.resolve()
        except OSError as exc:
            raise PathSafetyError(f"Unresolvable path: {rel_path!r}") from exc
        if real != self.root and not real.is_relative_to(self.root):
            raise PathSafetyError(f"Path escapes the campaign directory: {rel_path!r}")
        if must_exist and not full.exists():
            raise FileNotFoundError(f"No such file: {norm}")
        if editable and full.suffix.lower() != EDITABLE_EXT:
            raise PathSafetyError(f"Only {EDITABLE_EXT} files can be edited (got {rel_path!r})")
        return full

    def rel(self, full: Path) -> str:
        return full.resolve().relative_to(self.root).as_posix()

    # ----------------------------------------------------------------- listing

    def list_files(self, directory: str | None = None) -> list[dict]:
        base = self.root if not directory else self.resolve(directory, must_exist=True, editable=False)
        if base.is_file():
            raise MemoryError(f"{directory} is not a directory")
        entries: list[dict] = []
        for child in sorted(base.iterdir(), key=lambda c: (c.is_file(), c.name.lower())):
            if child.name.startswith(".") or child.name == "images":
                continue
            if child.is_dir():
                entries.append({"path": self.rel(child) + "/", "name": child.name, "type": "dir"})
            elif child.suffix.lower() == EDITABLE_EXT:
                st = child.stat()
                entries.append({
                    "path": self.rel(child), "name": child.name, "type": "file",
                    "size": st.st_size, "mtime": st.st_mtime,
                })
        return entries

    def tree(self) -> list[dict]:
        """Nested directory tree for the explorer UI."""
        def node(path: Path) -> dict:
            rel = self.rel(path)
            out = {"path": rel + "/", "name": path.name, "type": "dir", "children": []}
            for child in sorted(path.iterdir(), key=lambda c: (c.is_file(), c.name.lower())):
                if child.name.startswith(".") or child.name == "images":
                    continue
                if child.is_dir():
                    out["children"].append(node(child))
                elif child.suffix.lower() == EDITABLE_EXT:
                    out["children"].append(self._file_node(child))
            return out

        roots = [node(d) for d in sorted(self.root.iterdir())
                 if d.is_dir() and not d.name.startswith(".") and d.name != "images"]
        files = [self._file_node(f) for f in sorted(self.root.iterdir())
                 if f.is_file() and f.suffix.lower() == EDITABLE_EXT and not f.name.startswith(".")]
        return files + roots

    def _file_node(self, full: Path) -> dict:
        """Tree node for one file, with char-count info for the size warnings."""
        out = {"path": self.rel(full), "name": full.name, "type": "file"}
        try:
            text = full.read_text(encoding="utf-8")
        except OSError:
            return out
        fm, _ = fm_mod.parse(text)
        cap = char_limit(out["path"], fm)
        chars = len(text)
        out["chars"] = chars
        out["max_chars"] = cap
        out["pct"] = round(chars * 100 / cap) if cap else None
        return out

    def all_markdown(self) -> list[Path]:
        out = []
        for path in self.root.rglob("*.md"):
            if any(part.startswith(".") or part == "images" for part in path.parts):
                continue
            out.append(path)
        return sorted(out)

    # ------------------------------------------------------------------- reads

    def read(self, rel_path: str) -> FileRead:
        full = self.resolve(rel_path, must_exist=True)
        text = full.read_text(encoding="utf-8")
        fm, body = fm_mod.parse(text)
        st = full.stat()
        return FileRead(path=self.rel(full), content=text, frontmatter=fm, body=body,
                        hash=content_hash(text), size=st.st_size, mtime=st.st_mtime)

    def exists(self, rel_path: str) -> bool:
        try:
            return self.resolve(rel_path).exists()
        except (PathSafetyError, OSError):
            return False

    # ------------------------------------------------------------------ writes

    def _atomic_write(self, full: Path, text: str) -> None:
        full.parent.mkdir(parents=True, exist_ok=True)
        tmp = full.with_name(full.name + f".tmp-{os.getpid()}")
        try:
            tmp.write_text(text, encoding="utf-8", newline="\n")
            with open(tmp, "r+b") as fh:
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, full)
        finally:
            if tmp.exists():
                try:
                    tmp.unlink()
                except OSError:
                    pass

    def _record(self, rel_path: str, content: str, author: str, op: str,
                turn_id: int | None = None, detail: str = "") -> None:
        self.db.add_version(rel_path, content, content_hash(content), author, op, turn_id)
        self.db.add_change(author, op, rel_path, detail, turn_id)

    def create(self, rel_path: str, content: str, author: str = "player",
               frontmatter: dict | None = None, turn_id: int | None = None,
               max_chars: int | None = None) -> FileRead:
        full = self.resolve(rel_path)
        if full.exists():
            raise FileExistsError(f"File already exists: {self.rel(full)}")
        # Validate before writing anything.
        parsed_fm, parsed_body = fm_mod.parse(content)
        if frontmatter:
            merged = {**parsed_fm, **frontmatter}
            body = parsed_body
            if body and not body.startswith("\n"):
                body = "\n" + body  # canonical blank line after the closing ---
            text = fm_mod.render(merged, body)
        else:
            text = content
        if max_chars is not None and len(text) > max_chars:
            raise SizeLimitError(
                f"{self.rel(full)} would be {len(text)} chars — over its "
                f"{max_chars}-char limit. " + SIZE_GUIDANCE)
        fm_mod.parse(text)  # round-trip validation
        self._atomic_write(full, text)
        rel = self.rel(full)
        self._record(rel, text, author, "create", turn_id)
        return self.read(rel)

    def write(self, rel_path: str, content: str, author: str = "player",
              expected_hash: str | None = None, op: str = "update",
              turn_id: int | None = None, detail: str = "",
              max_chars: int | None = None) -> FileRead:
        full = self.resolve(rel_path, must_exist=True)
        rel = self.rel(full)
        current = self.read(rel)
        if expected_hash is not None and current.hash != expected_hash:
            raise FileConflictError(
                f"{rel} changed since it was read (expected {expected_hash[:8]}…, "
                f"actual {current.hash[:8]}…). Re-read the file and retry."
            )
        if max_chars is not None and len(content) > max_chars:
            raise SizeLimitError(
                f"{rel} would be {len(content)} chars — over its {max_chars}-char "
                f"limit. " + SIZE_GUIDANCE)
        fm_mod.parse(content)  # validate
        self._atomic_write(full, content)
        self._record(rel, content, author, op, turn_id, detail)
        return self.read(rel)

    def append(self, rel_path: str, text: str, author: str = "player",
               expected_hash: str | None = None, turn_id: int | None = None,
               max_chars: int | None = None) -> FileRead:
        current = self.read(rel_path)
        sep = "" if current.content.endswith("\n\n") else ("\n" if current.content.endswith("\n") else "\n\n")
        return self.write(rel_path, current.content + sep + text.strip("\n") + "\n",
                          author=author, expected_hash=expected_hash, op="append",
                          turn_id=turn_id, max_chars=max_chars)

    def set_frontmatter(self, rel_path: str, updates: dict | None = None,
                        remove_keys: list[str] | None = None, author: str = "player",
                        expected_hash: str | None = None,
                        turn_id: int | None = None) -> FileRead:
        current = self.read(rel_path)
        new_text = fm_mod.update_frontmatter(current.content, updates, remove_keys)
        return self.write(rel_path, new_text, author=author,
                          expected_hash=expected_hash, op="frontmatter", turn_id=turn_id)

    def replace_section(self, rel_path: str, heading: str, new_body: str,
                        author: str = "player", expected_hash: str | None = None,
                        turn_id: int | None = None,
                        max_chars: int | None = None) -> FileRead:
        """Replace the body under a Markdown heading, keeping the heading itself.

        The section ends at the next heading of the same or higher level (or EOF).
        """
        current = self.read(rel_path)
        lines = current.content.split("\n")
        target = self._norm_heading(heading)
        start = None
        level = 0
        for i, line in enumerate(lines):
            m = HEADING_RE.match(line)
            if m and self._norm_heading(m.group(2)) == target:
                start = i
                level = len(m.group(1))
                break
        if start is None:
            known = [m.group(2) for m in (HEADING_RE.match(l) for l in lines) if m]
            raise MemoryError(
                f"Section {heading!r} not found in {rel_path}. "
                f"Existing sections: {known or '(none)'}"
            )
        end = len(lines)
        for j in range(start + 1, len(lines)):
            m = HEADING_RE.match(lines[j])
            if m and len(m.group(1)) <= level:
                end = j
                break
        body_lines = new_body.strip("\n").split("\n")
        # The model naturally pastes a section back including its heading;
        # the heading above is kept, so drop a matching leading heading from
        # the body instead of doubling it. A different heading is content.
        if body_lines:
            hm = HEADING_RE.match(body_lines[0])
            if hm and self._norm_heading(hm.group(2)) == target:
                body_lines = body_lines[1:]
                while body_lines and not body_lines[0].strip():
                    body_lines = body_lines[1:]
        new_lines = lines[:start + 1] + [""] + body_lines + [""] + lines[end:]
        new_text = "\n".join(new_lines)
        return self.write(rel_path, new_text, author=author,
                          expected_hash=expected_hash, op="section", turn_id=turn_id,
                          detail=f"section {heading!r}", max_chars=max_chars)

    def size_info(self, rel_path: str) -> dict:
        """Chars / cap / pct / override for one file (UI size row + tree icons)."""
        fr = self.read(rel_path)
        cap = char_limit(fr.path, fr.frontmatter)
        override = False
        try:
            override = int(fr.frontmatter.get("max_chars")) > 0
        except (TypeError, ValueError):
            pass
        chars = len(fr.content)
        return {"chars": chars, "max_chars": cap,
                "pct": round(chars * 100 / cap) if cap else None,
                "override": override}

    @staticmethod
    def _norm_heading(text: str) -> str:
        return re.sub(r"\s+", " ", text.strip().lstrip("#").strip().lower())

    # ------------------------------------------------------- move / archive / delete

    def move(self, old_rel: str, new_rel: str, author: str = "player",
             turn_id: int | None = None, op: str = "move") -> FileRead:
        old_full = self.resolve(old_rel, must_exist=True)
        new_full = self.resolve(new_rel)
        old_rel_n = self.rel(old_full)
        new_rel_n = self.rel(new_full)
        if new_full.exists():
            raise FileExistsError(f"Target already exists: {new_rel_n}")
        if old_rel_n == new_rel_n:
            raise MemoryError("Source and target are the same")
        new_full.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old_full, new_full)
        # Keep version history attached to the file under its new path.
        with self.db.conn:
            self.db.conn.execute("UPDATE file_versions SET path=? WHERE path=?", (new_rel_n, old_rel_n))
        text = new_full.read_text(encoding="utf-8")
        old_fm, _ = fm_mod.parse(text)
        self._rewrite_links(old_rel_n, new_rel_n, old_fm.get("id"), author, turn_id)
        self._record(new_rel_n, text, author, op, turn_id, detail=f"from {old_rel_n}")
        return self.read(new_rel_n)

    def archive(self, rel_path: str, author: str = "player",
                turn_id: int | None = None) -> FileRead:
        full = self.resolve(rel_path, must_exist=True)
        rel = self.rel(full)
        name = full.stem
        target = f"Archive/{name}{full.suffix}"
        counter = 1
        while self.resolve(target).exists():
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
            target = f"Archive/{name}-{stamp}-{counter}{full.suffix}"
            counter += 1
        return self.move(rel, target, author=author, turn_id=turn_id, op="archive")

    PROTECTED_FILES = {"campaign.md"}

    def delete(self, rel_path: str, confirm: bool = False, author: str = "player",
               turn_id: int | None = None) -> None:
        if not confirm:
            raise MemoryError("Deletion requires confirm=true. Prefer archive_memory_file.")
        full = self.resolve(rel_path, must_exist=True)
        rel = self.rel(full)
        if rel in self.PROTECTED_FILES:
            raise MemoryError(f"{rel} is protected and cannot be deleted (archive it instead)")
        full.unlink()
        # Version rows are kept so the content is recoverable from the database.
        self.db.add_change(author, "delete", rel, "file deleted (versions retained)", turn_id)

    # ---------------------------------------------------------------- versions

    def versions(self, rel_path: str, limit: int = 50) -> list[dict]:
        full = self.resolve(rel_path, must_exist=False)
        return [dict(row) for row in self.db.versions(self.rel(full), limit)]

    def restore(self, version_id: int, author: str = "player",
                turn_id: int | None = None) -> FileRead:
        row = self.db.conn.execute(
            "SELECT path, content FROM file_versions WHERE id=?", (version_id,)
        ).fetchone()
        if row is None:
            raise MemoryError(f"No such version: {version_id}")
        rel = row["path"]
        if self.exists(rel):
            return self.write(rel, row["content"], author=author, op="restore", turn_id=turn_id)
        full = self.resolve(rel)
        self._atomic_write(full, row["content"])
        self._record(rel, row["content"], author, "restore", turn_id)
        return self.read(rel)

    # ----------------------------------------------------------------- search

    def search(self, query: str, directory: str | None = None, limit: int = 8,
               include_archived: bool = False) -> list[dict]:
        terms = [t for t in re.split(r"[^a-z0-9àâçéèêëîïôûùüÿñæœ]+", query.lower())
                 if t and t not in _STOPWORDS]
        if not terms:
            return []
        results: list[dict] = []
        for path in self.all_markdown():
            rel = self.rel(path)
            if rel.startswith("Archive/") and not include_archived:
                continue
            if directory and not rel.startswith(directory.strip("/") + "/"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            fm, body = fm_mod.parse(text)
            low_body = body.lower()
            title = f"{path.stem} {fm.get('name', '')} {fm.get('id', '')}".lower()
            meta = " ".join(str(fm.get(k, "")) for k in ("tags", "aliases", "description")).lower()
            score = 0
            for term in terms:
                if term in title:
                    score += 5
                if term in meta:
                    score += 3
                score += min(low_body.count(term), 10)
            if score <= 0:
                continue
            snippet = self._snippet(body, terms)
            results.append({"path": rel, "name": path.stem, "score": score, "snippet": snippet})
        results.sort(key=lambda r: (-r["score"], r["path"]))
        return results[:limit]

    @staticmethod
    def _snippet(body: str, terms: list[str], width: int = 180) -> str:
        for line in body.split("\n"):
            low = line.lower()
            if any(t in low for t in terms):
                line = line.strip()
                return line if len(line) <= width else line[:width].rstrip() + "…"
        flat = " ".join(body.split())
        return flat[:width] + ("…" if len(flat) > width else "")

    # -------------------------------------------------------------- wiki links

    def id_index(self) -> dict[str, str]:
        index: dict[str, str] = {}
        for path in self.all_markdown():
            try:
                fm, _ = fm_mod.parse(path.read_text(encoding="utf-8"))
            except (OSError, fm_mod.FrontmatterError):
                continue
            ident = fm.get("id")
            if isinstance(ident, str) and ident:
                index.setdefault(ident, self.rel(path))
        return index

    def resolve_link(self, target: str) -> str | None:
        """Resolve a [[target]] to a relative path by id, path, or file stem."""
        target = target.strip()
        if not target:
            return None
        by_id = self.id_index()
        if target in by_id:
            return by_id[target]
        candidate = target if target.lower().endswith(EDITABLE_EXT) else target + EDITABLE_EXT
        try:
            full = self.resolve(candidate)
        except (PathSafetyError, MemoryError):
            full = None
        if full is not None and full.exists():
            return self.rel(full)
        stem = target.lower()
        for path in self.all_markdown():
            if path.stem.lower() == stem:
                return self.rel(path)
        return None

    def _rewrite_links(self, old_rel: str, new_rel: str, old_id: str | None,
                       author: str, turn_id: int | None) -> None:
        """Point path-based wiki links at the new location (id links never break)."""
        old_variants = {old_rel, old_rel[: -len(EDITABLE_EXT)] if old_rel.endswith(EDITABLE_EXT) else old_rel}
        for path in self.all_markdown():
            rel = self.rel(path)
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if "[[" not in text:
                continue

            def repl(m: re.Match) -> str:
                whole, target = m.group(0), m.group(1)
                alias = ""
                if "|" in whole:
                    inner = whole[2:-2]  # strip [[ and ]]
                    if "|" in inner:
                        alias = "|" + inner.split("|", 1)[1]
                if target.strip() in old_variants:
                    return f"[[{new_rel}{alias}]]"
                return whole  # id-based links and other targets are untouched

            new_text = LINK_RE.sub(repl, text)
            if new_text != text:
                self._atomic_write(path, new_text)
                self.db.add_change(author, "link-update", rel, f"links updated after {old_rel} -> {new_rel}", turn_id)