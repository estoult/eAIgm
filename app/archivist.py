"""The coherence archivist pass: a bounded LLM reflection over campaign memory.

Memory-hygiene reflection: the archivist replays what
the campaign "knows" (the memory files + the recent conversation), records what the latest story beat established, and finds
incoherences — stale relative time, a wrong location, superseded items,
duplicated or contradictory notes, missing calendar stamps — and repairs them
with the validated campaign-file tools. Strict rules: no invention (only
rephrase, consolidate, re-stamp, move or remove what the story established),
no deletion (archive instead), Skills/ untouched, recency wins conflicts.

The pass writes no narration and never touches the transcript; its output is
a report plus file changes (recorded without a turn id). It runs under the
same memory lock as a GM turn, so the notebook cannot be edited concurrently.
"""
from __future__ import annotations

import asyncio
import json
from typing import Awaitable, Callable

from .conventions import conventions_rule
from .context_builder import file_size_watch
from .providers.base import ProviderError
from .tools import TOOLS, ToolExecutor
from .turn_engine import TurnBusy

Emit = Callable[[dict], Awaitable[None]] | None

MAX_NOTEBOOK_CHARS = 60000     # campaign files included in the audit context
MAX_TRANSCRIPT_CHARS = 20000   # recent conversation tail included

CANON_DIRS = ("World", "Characters", "Items", "Places", "Journal",
              "Memories/sessions")

ARCHIVIST_SYSTEM = """You are the Archivist of a persistent text RPG campaign. You run automatically after every scene. The narrator has just written a new story beat and is READ-ONLY: it never edits files, it only writes the story. You are the only writer of the campaign notebook (the memory files below): record what the story has now established, then keep the notebook clean. Work in this order:

1. REPLAY — read the recent conversation and the campaign notebook; understand what is actually true in the story now, and what the notebook is missing or has stale.
2. RECORD — write into the notebook everything the narrator explicitly established that is NOT yet recorded: a new or changed character, place or item; a plot beat; a thread opened, advanced or resolved; a to-do added or ticked off; the day advancing; the current location; stock or world-state changes. Record ONLY what the story actually stated — you are a transcriber and organizer, never an inventor. Never add facts, names, items or events the narration did not establish.
3. SANITIZE — check the memory files against the story:
   - TIME: relative words that go stale ("this morning", "today", "tomorrow", "the next beat") must become "Day N" stamps (the calendar is campaign.md frontmatter `day`, shown below). Headings like "(this afternoon)" are wrong once the day moved on.
   - CALENDAR: campaign.md must carry a `day` field. Never invent time travel: only fix what the story actually shows.
   - LOCATION: campaign.md current_location must match where the story actually is now.
   - INVENTORY (Items/): items that changed hands or were resolved (a note delivered, a remedy consumed) must show it — truthful owner/quantity and a clear resolved status; stale stock notes updated.
   - THREADS & TODO: Journal/threads.md holds the CURRENT state of each thread (not a replay log of every beat); actionable commitments live in Journal/todo.md as '- [ ]' items (ticked '- [x]' when done).
   - SEEDS: Journal/seeds.md is staging — unspoken setups the narrator imagined, not canon, not yet told to the player. If the story has now introduced a planted seed, promote it: record its substance in the right canon file (character, place, item or thread) and remove it from the seed list. Prune seeds that are stale, resolved, or no longer relevant. Never promote a seed the narration has not actually established.
   - DUPLICATES: repeated sections, near-identical bullets, variant headings — consolidate to one canonical version (recency wins).
   - ONE RECORD PER ENTITY: two files covering the same character, place or item — merge into the canonical one and archive the duplicate.
   - CONTRADICTIONS: between files, or between a file and the story — the most recent story evidence wins; fix the file.
   - SIZE: files over their char limit (the File size watch below lists them) must be sanitized — keep important facts as bare facts (drop the dialog context around them), consolidate duplicates, split overflow into companion files, archive low-relevance details. Shrinking is the goal; never pad or invent to fill space.
4. REPAIR — apply what you recorded and fixed with your tools (create_memory_file, update_memory_file, set_frontmatter, archive_memory_file…). Small, targeted edits. When in doubt about a fact, keep it and report it.
5. REPORT — finish with a short Markdown report: what you recorded, what you changed (one line per change with its reason), and anything you found but deliberately left alone.

Hard rules: record only what the story established — never invent lore, names or events; never delete files (archive instead); never touch Skills/; preserve established facts, names and causality exactly; if the story added nothing new and everything is already coherent, change nothing and say so."""

# Standard section conventions (app/conventions.py) — appended so the archivist
# writes new entity content into, and reorganizes existing prose into, consistent
# sections (Characters/Places/Items). Single source of truth: conventions.py.
ARCHIVIST_SYSTEM = ARCHIVIST_SYSTEM + "\n\n" + conventions_rule()


async def _safe_emit(emit: Emit, event: dict) -> None:
    if emit is None:
        return
    try:
        await emit(event)
    except Exception:
        pass  # a broken SSE consumer must not kill the pass


class ArchivistPass:
    """One bounded coherence pass over the campaign notebook."""

    def __init__(self, campaign, chat_provider, image_provider=None, cfg: dict | None = None,
                 turn_id: int | None = None):
        self.campaign = campaign
        self.provider = chat_provider
        self.image_provider = image_provider
        # When run automatically after a turn, record file versions against that
        # turn, so the dialog can later be rolled back with full version fidelity.
        self.turn_id = turn_id
        cfg = cfg if isinstance(cfg, dict) else {}
        archivist_cfg = cfg.get("archivist", {})
        turn_cfg = cfg.get("turn", {})
        self.max_iterations = max(1, int(archivist_cfg.get("max_iterations", 12)))
        self.max_tool_calls = max(1, int(turn_cfg.get("max_tool_calls", 24)))
        self.recent_messages = max(5, int(archivist_cfg.get("recent_messages", 40)))
        # The archivist transcribes and sanitizes — accuracy over creativity. Low
        # temperature keeps it from inventing facts the story never stated.
        self.temperature = float(archivist_cfg.get("temperature", 0.3))
        self._cancel = asyncio.Event()

    def cancel(self) -> None:
        self._cancel.set()

    # -- context ---------------------------------------------------------------

    def _notebook(self) -> str:
        """Concatenated canon files (bounded). Skills and Archive are excluded:
        skills are GM instructions, archived files are retired history."""
        store = self.campaign.store
        parts: list[str] = []
        total = 0
        for d in CANON_DIRS:
            if total >= MAX_NOTEBOOK_CHARS:
                break
            try:
                entries = store.list_files(d)
            except Exception:
                continue
            for e in sorted(entries, key=lambda x: x["path"]):
                if total >= MAX_NOTEBOOK_CHARS:
                    break
                if e["type"] != "file":
                    continue
                try:
                    fr = store.read(e["path"])
                except Exception:
                    continue
                chunk = f"### FILE: {fr.path}\n\n{fr.content}"
                if total + len(chunk) > MAX_NOTEBOOK_CHARS:
                    room = MAX_NOTEBOOK_CHARS - total
                    if room > 400:
                        parts.append(chunk[:room] + "\n…(truncated)")
                    break
                parts.append(chunk)
                total += len(chunk)
        return "\n\n".join(parts)

    def _transcript(self) -> str:
        rows = self.campaign.db.messages()[-self.recent_messages:]
        lines = []
        for m in rows:
            role = m["role"]
            if role == "player":
                lines.append(f"PLAYER: {m['content']}")
            elif role == "gm":
                lines.append(f"GM: {m['content']}")
        text = "\n\n".join(lines)
        if len(text) > MAX_TRANSCRIPT_CHARS:
            text = "…\n" + text[-MAX_TRANSCRIPT_CHARS:]
        return text or "(no conversation yet)"

    def _context(self) -> list[dict]:
        camp = self.campaign
        header = (f"# Campaign calendar\n\nThe campaign calendar stands at "
                  f"Day {camp.day} (campaign.md frontmatter `day`).")
        loc = camp.current_location
        header += f"\n\n# Current location\n\n{loc or '(unset)'}"
        watch = file_size_watch(camp.store)
        if watch:
            lines = [f"- {w['path']} — {w['chars']}/{w['max_chars']} chars ({w['pct']}%)"
                     for w in watch]
            header += "\n\n# File size watch\n\n" + "\n".join(lines)
        system = (ARCHIVIST_SYSTEM + "\n\n" + header
                  + "\n\n# Campaign notebook (authoritative files)\n\n"
                  + self._notebook())
        user = ("# Recent conversation (most recent last)\n\n" + self._transcript()
                + "\n\n# Task\n\nAudit the notebook against the story and repair any "
                  "incoherences with your tools. Then report what you changed. If "
                  "everything is already coherent, change nothing.")
        return [{"role": "system", "content": system},
                {"role": "user", "content": user}]

    # -- run -------------------------------------------------------------------

    async def run(self, emit: Emit = None) -> dict:
        db = self.campaign.db
        if db.turn_state != "idle":
            raise TurnBusy(db.turn_state)
        # NOTE: no _cancel.clear() here — a cancel() issued before the run must
        # be honored; the finally block clears the flag after every run.

        status = "complete"
        error: str | None = None
        report = ""
        iterations = 0
        tool_calls_total = 0
        tokens_in = tokens_out = 0

        try:
            db.set_turn_state("generating")
            await _safe_emit(emit, {"event": "status",
                                    "data": {"state": "generating", "mode": "archivist"}})
            messages = self._context()
            tools = TOOLS if getattr(self.provider, "supports_tools", False) else None
            tools_enabled = tools is not None
            executor = ToolExecutor(self.campaign, self.image_provider, turn_id=self.turn_id)
            executed_ids: set[str] = set()

            while True:
                if self._cancel.is_set():
                    status = "cancelled"
                    break

                if iterations >= self.max_iterations:
                    # Out of tool iterations: force one final report, tools off.
                    try:
                        final = await self.provider.chat(messages, tools=None,
                                                         temperature=self.temperature)
                    except ProviderError as exc:
                        status, error = "error", str(exc)
                        break
                    tokens_in += final.tokens_in
                    tokens_out += final.tokens_out
                    if final.content:
                        report = final.content
                    break

                iterations += 1
                await _safe_emit(emit, {"event": "archivist_status",
                                        "data": {"iteration": iterations,
                                                 "max_iterations": self.max_iterations}})
                try:
                    result = await self.provider.chat(messages, tools=tools,
                                                      temperature=self.temperature)
                except ProviderError as exc:
                    status, error = "error", str(exc)
                    break
                tokens_in += result.tokens_in
                tokens_out += result.tokens_out

                if not result.tool_calls:
                    report = result.content or report  # final report (or empty)
                    break

                if result.content:
                    report = result.content  # interim prose — fallback report

                # Normalize tool calls (stable ids) and record the assistant turn.
                normalized = []
                assistant_calls = []
                for i, raw in enumerate(result.tool_calls):
                    call_id = raw.id or f"archivist_{iterations}_{i + 1}"
                    normalized.append((call_id, raw.name, raw.arguments))
                    assistant_calls.append({"id": call_id, "type": "function",
                                            "function": {"name": raw.name,
                                                         "arguments": raw.arguments or "{}"}})
                messages.append({"role": "assistant",
                                 "content": result.content or None,
                                 "tool_calls": assistant_calls})

                if not tools_enabled:
                    # Model emitted tool calls but tools are unavailable: keep the
                    # protocol valid with synthetic results, then finish.
                    for call_id, _name, _args in normalized:
                        messages.append({"role": "tool", "tool_call_id": call_id,
                                         "content": "[tool calls are unavailable]"})
                    report = report or result.content or ""
                    break

                over_limit = tool_calls_total + len(normalized) > self.max_tool_calls
                for call_id, name, arguments in normalized:
                    if self._cancel.is_set():
                        break
                    if over_limit:
                        tool_result, ok = "[not executed: archivist tool limit reached]", False
                    elif call_id in executed_ids:
                        tool_result, ok = "[duplicate tool call ignored]", True
                    else:
                        executed_ids.add(call_id)
                        tool_calls_total += 1
                        try:
                            args = json.loads(arguments) if (arguments or "").strip() else {}
                            if not isinstance(args, dict):
                                raise ValueError("arguments must be a JSON object")
                        except (ValueError, TypeError):
                            tool_result, ok = "Error: arguments are not valid JSON object", False
                        else:
                            tool_result, ok = await executor.execute(name, args)
                    await _safe_emit(emit, {"event": "tool",
                                            "data": {"name": name, "ok": ok,
                                                     "detail": tool_result[:200]}})
                    messages.append({"role": "tool", "tool_call_id": call_id,
                                     "content": tool_result})

                if over_limit:
                    messages.append({"role": "user",
                                     "content": "[system] Archivist tool limit reached. "
                                                "Write your report now; do not call tools."})
                    tools = None
                    tools_enabled = False

            await _safe_emit(emit, {"event": "status",
                                    "data": {"state": status, "mode": "archivist"}})
        finally:
            db.set_turn_state("idle")
            self._cancel.clear()

        return {"status": status, "error": error, "report": report,
                "iterations": iterations, "tool_calls": tool_calls_total,
                "tokens_in": tokens_in, "tokens_out": tokens_out}