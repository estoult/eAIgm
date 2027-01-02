"""Per-campaign SQLite database.

The Markdown files under the campaign directory are the source of truth for
narrative knowledge. The database holds what the memory document assigns to it:
conversation history, turn processing state, tool-call log, file version
history, change log, image registry, and small metadata keys.

Schema migrations are idempotent and additive; ``schema_version`` lives in the
``meta`` table.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS turns (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    status            TEXT NOT NULL DEFAULT 'running',
    error             TEXT,
    model             TEXT,
    player_message_id INTEGER,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    tokens_in         INTEGER DEFAULT 0,
    tokens_out        INTEGER DEFAULT 0,
    tool_call_count   INTEGER DEFAULT 0,
    iterations        INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id    INTEGER REFERENCES turns(id),
    role       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'narrative',
    content    TEXT NOT NULL,
    image_path TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_turn ON messages(turn_id);

CREATE TABLE IF NOT EXISTS tool_calls (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    turn_id    INTEGER NOT NULL REFERENCES turns(id),
    seq        INTEGER NOT NULL,
    call_id    TEXT,
    name       TEXT NOT NULL,
    args       TEXT,
    result     TEXT,
    ok         INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tool_calls_turn ON tool_calls(turn_id);

CREATE TABLE IF NOT EXISTS file_versions (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    path         TEXT NOT NULL,
    content      TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    author       TEXT NOT NULL,
    op           TEXT NOT NULL,
    turn_id      INTEGER,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_versions_path ON file_versions(path);

CREATE TABLE IF NOT EXISTS changes (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    turn_id INTEGER,
    author  TEXT NOT NULL,
    op      TEXT NOT NULL,
    path    TEXT,
    detail  TEXT
);

CREATE TABLE IF NOT EXISTS images (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    path        TEXT NOT NULL,
    prompt      TEXT,
    purpose     TEXT,
    entity_path TEXT,
    provider    TEXT,
    model       TEXT,
    turn_id     INTEGER
);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class CampaignDB:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.migrate()

    # -- schema ---------------------------------------------------------------

    def migrate(self) -> None:
        """Idempotent, additive migrations."""
        with self.conn:
            self.conn.executescript(_SCHEMA)
            version = self._meta_int("schema_version", 0)
            if version < 1:
                # Migration 1: baseline schema (the DDL above). Future migrations
                # append ALTER/CREATE statements here guarded by version checks.
                self._set_meta("schema_version", str(SCHEMA_VERSION))

    def checkpoint(self) -> None:
        """Force the WAL into the main database file (so copies/zips are complete)."""
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self) -> None:
        try:
            self.checkpoint()
        except Exception:
            pass
        self.conn.close()

    # -- meta -----------------------------------------------------------------

    def _meta_int(self, key: str, default: int = 0) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        try:
            return int(row["value"]) if row else default
        except (TypeError, ValueError):
            return default

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def get_meta(self, key: str, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value) -> None:
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False)
        with self.conn:
            self._set_meta(key, value)

    def get_meta_json(self, key: str, default=None):
        raw = self.get_meta(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default

    # -- turn state -----------------------------------------------------------

    @property
    def turn_state(self) -> str:
        return self.get_meta("turn_state", "idle")

    def set_turn_state(self, state: str) -> None:
        assert state in ("idle", "generating", "applying_changes", "error_recovery")
        self.set_meta("turn_state", state)

    # -- turns ------------------------------------------------------------------

    def create_turn(self, model: str, player_message_id: int | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO turns(status, model, player_message_id, started_at) VALUES('running', ?, ?, ?)",
                (model, player_message_id, utcnow()),
            )
            return int(cur.lastrowid)

    def finish_turn(self, turn_id: int, status: str, error: str | None = None,
                    tokens_in: int = 0, tokens_out: int = 0,
                    tool_calls: int = 0, iterations: int = 0) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE turns SET status=?, error=?, tokens_in=?, tokens_out=?, "
                "tool_call_count=?, iterations=?, finished_at=? WHERE id=?",
                (status, error, tokens_in, tokens_out, tool_calls, iterations, utcnow(), turn_id),
            )

    def get_turn(self, turn_id: int):
        row = self.conn.execute("SELECT * FROM turns WHERE id=?", (turn_id,)).fetchone()
        return dict(row) if row else None

    def recover_interrupted_turns(self) -> int:
        """Mark turns left 'running' by a crash as interrupted; release the lock."""
        with self.conn:
            cur = self.conn.execute(
                "UPDATE turns SET status='interrupted', finished_at=?, "
                "error='Turn interrupted (application restart)' WHERE status IN ('running','applying_changes')",
                (utcnow(),),
            )
            self._set_meta("turn_state", "idle")
        return cur.rowcount

    # -- messages ---------------------------------------------------------------

    def add_message(self, role: str, kind: str, content: str,
                    turn_id: int | None = None, image_path: str | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO messages(turn_id, role, kind, content, image_path, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (turn_id, role, kind, content, image_path, utcnow()),
            )
            return int(cur.lastrowid)

    def messages(self, after_id: int = 0, limit: int | None = None) -> list[sqlite3.Row]:
        sql = "SELECT * FROM messages WHERE id > ? ORDER BY id ASC"
        args: list = [after_id]
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def last_message_id(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()
        return int(row["m"])

    def get_message(self, message_id: int):
        row = self.conn.execute("SELECT * FROM messages WHERE id=?",
                                (message_id,)).fetchone()
        return dict(row) if row else None

    def message_count_since(self, message_id: int) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS c FROM messages WHERE id > ?", (message_id,)).fetchone()
        return int(row["c"])

    # -- tool calls ---------------------------------------------------------------

    def add_tool_call(self, turn_id: int, seq: int, call_id: str | None, name: str,
                      args: str, result: str, ok: bool) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO tool_calls(turn_id, seq, call_id, name, args, result, ok, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (turn_id, seq, call_id, name, args, result, int(ok), utcnow()),
            )

    def tool_calls_for_turn(self, turn_id: int) -> list[sqlite3.Row]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM tool_calls WHERE turn_id=? ORDER BY seq", (turn_id,)
        ).fetchall()]

    # -- file versions ---------------------------------------------------------

    def add_version(self, path: str, content: str, content_hash: str, author: str,
                    op: str, turn_id: int | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO file_versions(path, content, content_hash, author, op, turn_id, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (path, content, content_hash, author, op, turn_id, utcnow()),
            )
            return int(cur.lastrowid)

    def versions(self, path: str, limit: int = 50) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT id, path, content_hash, author, op, turn_id, created_at, length(content) AS size "
            "FROM file_versions WHERE path=? ORDER BY id DESC LIMIT ?",
            (path, limit),
        ).fetchall()

    def version_content(self, version_id: int) -> str | None:
        row = self.conn.execute(
            "SELECT content FROM file_versions WHERE id=?", (version_id,)
        ).fetchone()
        return row["content"] if row else None

    # -- change log -------------------------------------------------------------

    def add_change(self, author: str, op: str, path: str | None, detail: str = "",
                   turn_id: int | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO changes(ts, turn_id, author, op, path, detail) VALUES(?,?,?,?,?,?)",
                (utcnow(), turn_id, author, op, path, detail),
            )

    def changes(self, turn_id: int | None = None, limit: int = 100) -> list[sqlite3.Row]:
        if turn_id is not None:
            return [dict(r) for r in self.conn.execute(
                "SELECT * FROM changes WHERE turn_id=? ORDER BY id DESC LIMIT ?", (turn_id, limit)
            ).fetchall()]
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM changes ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]

    # -- dialog rollback (cascade delete) ---------------------------------------

    def turn_for_player_message(self, message_id: int):
        """The turn a player message started, if any."""
        row = self.conn.execute("SELECT * FROM turns WHERE player_message_id=?",
                                (message_id,)).fetchone()
        return dict(row) if row else None

    def max_version_created_at(self) -> str | None:
        """Newest file_versions timestamp. Used to test whether a cutoff is
        'version-clean' (nothing at all was written after it)."""
        row = self.conn.execute("SELECT MAX(created_at) AS m FROM file_versions").fetchone()
        return row["m"]

    def paths_modified_since(self, cutoff: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT path FROM file_versions WHERE created_at >= ?", (cutoff,)
        ).fetchall()
        return [r["path"] for r in rows]

    def latest_version_before(self, path: str, cutoff: str) -> str | None:
        """Content of the newest version of *path* strictly before *cutoff*."""
        row = self.conn.execute(
            "SELECT content FROM file_versions WHERE path=? AND created_at < ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (path, cutoff)
        ).fetchone()
        return row["content"] if row else None

    def delete_messages_from(self, message_id: int) -> int:
        with self.conn:
            cur = self.conn.execute("DELETE FROM messages WHERE id >= ?", (message_id,))
            return cur.rowcount

    def delete_turns_from(self, turn_id: int) -> int:
        with self.conn:
            cur = self.conn.execute("DELETE FROM turns WHERE id >= ?", (turn_id,))
            return cur.rowcount

    def delete_turns_started_since(self, cutoff: str) -> int:
        with self.conn:
            cur = self.conn.execute("DELETE FROM turns WHERE started_at >= ?", (cutoff,))
            return cur.rowcount

    def prune_records_since(self, cutoff: str) -> dict[str, int]:
        """Drop version/change/tool-call rows created at or after *cutoff*.

        Run this BEFORE deleting turns: tool_calls carry a foreign key to
        turns, so their rows must go first to satisfy the constraint.
        """
        with self.conn:
            versions = self.conn.execute(
                "DELETE FROM file_versions WHERE created_at >= ?", (cutoff,)).rowcount
            changes = self.conn.execute(
                "DELETE FROM changes WHERE ts >= ?", (cutoff,)).rowcount
            tool_calls = self.conn.execute(
                "DELETE FROM tool_calls WHERE created_at >= ?", (cutoff,)).rowcount
        return {"versions": versions, "changes": changes, "tool_calls": tool_calls}

    # -- images -----------------------------------------------------------------

    def add_image(self, path: str, prompt: str, purpose: str, entity_path: str | None,
                  provider: str, model: str, turn_id: int | None = None) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO images(ts, path, prompt, purpose, entity_path, provider, model, turn_id) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (utcnow(), path, prompt, purpose, entity_path, provider, model, turn_id),
            )
            return int(cur.lastrowid)

    def images_for_entity(self, entity_path: str) -> list[sqlite3.Row]:
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM images WHERE entity_path=? ORDER BY id DESC", (entity_path,)
        ).fetchall()]