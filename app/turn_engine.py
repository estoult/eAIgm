"""Turn orchestration: the game loop.

A player submission runs a bounded multi-iteration loop:

1. persist the player message, open a turn record, lock campaign state
2. assemble context (system instructions + campaign state + retrieved
   memories + skill catalog + recent conversation)
3. ask the GM model for a response (streaming when supported)
4. validate and execute any tool calls (memory / skills / images), feeding
   results back to the model
5. repeat until the model produces a final narrative or limits/cancellation
   intervene
6. when a completed turn used no tools at all, run one bounded memory
   housekeeping pass (the "drift" case: narration without notebook upkeep)
7. persist messages, run session summarization when due, release the lock

Guards: max iterations, max tool calls per turn, duplicate tool-call-id
protection, repeated identical-call strikes, a bounded transient-error retry
budget (only before any delta was emitted), cancellation, crash recovery of
stale turns. A failed image request or model error never corrupts committed
state, and every tool result — including synthetic ones for skipped calls —
keeps the conversation protocol valid.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from typing import Awaitable, Callable

from .context_builder import ContextBuilder
from .providers.base import ProviderError
from .summarizer import Summarizer
from .tools import TOOLS, ToolExecutor

Emit = Callable[[dict], Awaitable[None]] | None

MESSAGE_SEP_RE = re.compile(r"^\s*-{3,}\s*$", re.M)

MEMORY_PASS_PROMPT = (
    "[system] Your narration for this turn is complete and has been recorded. "
    "Now run the end-of-turn memory check. Review the Memory protocol checklist "
    "(LOCATION, PEOPLE, THINGS, COMMITMENTS & MYSTERIES, WORLD STATE, SKILLS, CALENDAR, FILE SIZE) "
    "against everything that just happened in your narration. If any memory file "
    "should change — a place visited or altered, an NPC introduced or changed, an "
    "item gained, lost, resolved or changed hands, a promise or mystery opened, a "
    "to-do added or ticked, stock or world state changed — apply the updates now "
    "with your tools: replace_section for sections whose state evolved, append only "
    "for genuinely new material — never re-append content that already exists. If the "
    "story crossed a night or skipped time, call advance_day and stamp the notes you "
    "touch with 'Day N' instead of relative words that go stale. If and only if "
    "nothing in the persistent world state changed, reply with exactly: NONE"
)


class TurnBusy(Exception):
    def __init__(self, state: str):
        super().__init__(f"A turn is already active (state: {state})")
        self.state = state


def split_messages(content: str) -> list[str]:
    """Split GM output into distinct messages on lines containing only ---."""
    parts = MESSAGE_SEP_RE.split(content)
    return [p.strip() for p in parts if p and p.strip()]


DUP_CONTAINMENT = 0.7   # word-set overlap (÷ smaller set) that counts as "re-narrated"
DUP_MIN_CHARS = 200     # short beats naturally share words — exempt from the guard


def _word_set(text: str) -> set:
    return set(re.sub(r"[^a-z0-9 ]", " ", text.lower()).split())


def is_near_duplicate(candidate: str, recorded: list) -> bool:
    """True when `candidate` re-narrates a GM message already recorded this turn.

    The model sometimes writes a beat alongside a tool call (persisted and
    shown to the player), then re-narrates the same scene as its final message.
    Metric: word-set CONTAINMENT (overlap coefficient) |A∩B| / min(|A|,|B|) —
    "is the candidate covered by an earlier message". Jaccard (÷ union) was
    blind to subset re-narrations: a 227-char message fully contained in a
    1431-char one scored only 0.23 (real save, turn 13), slipping under the
    bar. Calibrated on real data: subset/paraphrase rewrites score 0.90-1.00,
    genuine continuations and new narration 0.28-0.52. Short messages are
    exempt — brief beats naturally reuse words.
    """
    if len(candidate) < DUP_MIN_CHARS:
        return False
    cand = _word_set(candidate)
    if not cand:
        return False
    for prev in recorded:
        if len(prev) < DUP_MIN_CHARS:
            continue
        other = _word_set(prev)
        smallest = min(len(cand), len(other))
        if smallest and len(cand & other) / smallest >= DUP_CONTAINMENT:
            return True
    return False


async def _safe_emit(emit: Emit, event: dict) -> None:
    if emit is None:
        return
    try:
        await emit(event)
    except Exception:
        pass  # a broken SSE consumer must not kill the turn


class TurnEngine:
    def __init__(self, campaign, cfg: dict, chat_provider, image_provider=None):
        self.campaign = campaign
        self.cfg = cfg
        self.provider = chat_provider
        self.image_provider = image_provider
        turn_cfg = cfg.get("turn", {})
        self.max_iterations = int(turn_cfg.get("max_iterations", 8))
        self.max_tool_calls = int(turn_cfg.get("max_tool_calls", 24))
        self.retry_delay = float(turn_cfg.get("retry_delay", 2.0))
        self.max_transient_retries = 2
        self.memory_pass = bool(turn_cfg.get("memory_pass", True))
        self._cancel = asyncio.Event()

    def cancel(self) -> None:
        self._cancel.set()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    # ---------------------------------------------------------------------- run

    async def run(self, player_text: str | None = None, emit: Emit = None,
                  player_msg_id: int | None = None) -> dict:
        """Run one GM turn.

        player_text: a new player message — stored, then answered.
        player_msg_id: retry an existing player message (e.g. after an
            interrupted or failed turn) — answered again, never stored twice.
        """
        db = self.campaign.db
        if db.turn_state != "idle":
            raise TurnBusy(db.turn_state)
        if player_msg_id is not None:
            row = db.get_message(player_msg_id)
            if row is None or row.get("role") != "player":
                raise ValueError("player_msg_id does not reference a player message")
            player_text = row["content"]
        if not (player_text or "").strip():
            raise ValueError("Message text is required")
        self._cancel.clear()

        status = "complete"
        error: str | None = None
        turn_id: int | None = None
        tokens_in = tokens_out = tool_calls_total = iterations = 0
        messages_written = 0
        transient_retries = 0

        try:
            db.set_turn_state("generating")
            if player_msg_id is None:
                player_msg_id = db.add_message("player", "narrative", player_text)
            turn_id = db.create_turn(model=getattr(self.provider, "model", ""),
                                     player_message_id=player_msg_id)
            await _safe_emit(emit, {"event": "status",
                                    "data": {"state": "generating", "turn_id": turn_id}})

            builder = ContextBuilder(self.campaign, self.cfg)
            llm_messages, _report = builder.build()
            tools = TOOLS if getattr(self.provider, "supports_tools", True) else None
            tools_enabled = tools is not None

            final_content: str | None = None
            executed_ids: set[str] = set()
            repeat_counts: dict[str, int] = {}
            strikes = 0
            seq = 0
            recorded_gm_parts: list[str] = []  # GM messages persisted this turn (re-narration guard)

            while True:
                if self._cancel.is_set():
                    status = "cancelled"
                    break

                if iterations >= self.max_iterations:
                    result = await self._force_final(llm_messages)
                    if isinstance(result, ProviderError):
                        status, error = "error", str(result)
                        break
                    tokens_in += result.tokens_in
                    tokens_out += result.tokens_out
                    final_content = result.content
                    break

                iterations += 1
                delta_count = [0]
                delta_buffer: list[str] = []

                def on_delta(text: str) -> None:
                    delta_count[0] += 1
                    delta_buffer.append(text)

                async def pump() -> None:
                    while True:
                        if delta_buffer:
                            chunk = "".join(delta_buffer)
                            delta_buffer.clear()
                            await _safe_emit(emit, {"event": "delta",
                                                    "data": {"text": chunk}})
                        if stream_task.done() and not delta_buffer:
                            break
                        await asyncio.sleep(0.03)

                stream_task = asyncio.create_task(self.provider.stream_chat(
                    llm_messages, tools=tools, on_delta=on_delta,
                    should_cancel=self._cancel.is_set))
                pump_task = asyncio.create_task(pump())
                try:
                    result = await stream_task
                except ProviderError as exc:
                    if (exc.transient and delta_count[0] == 0
                            and transient_retries < self.max_transient_retries):
                        transient_retries += 1
                        db.set_turn_state("error_recovery")
                        await _safe_emit(emit, {"event": "status",
                                                "data": {"state": "error_recovery",
                                                         "turn_id": turn_id}})
                        await asyncio.sleep(self.retry_delay)
                        db.set_turn_state("generating")
                        iterations -= 1
                        continue
                    result = None
                    status, error = "error", str(exc)
                finally:
                    if not stream_task.done():
                        stream_task.cancel()
                    await asyncio.gather(pump_task, return_exceptions=True)

                if status == "error":
                    break
                assert result is not None

                if result.cancelled:
                    status = "cancelled"
                    if result.content.strip():
                        final_content = result.content
                    break

                tokens_in += result.tokens_in
                tokens_out += result.tokens_out

                has_tools = bool(result.tool_calls) and tools_enabled
                if result.content.strip() and not has_tools:
                    final_content = result.content
                    break

                # Content accompanying tool calls is narration too — persist it
                # (unless it re-narrates a beat already recorded this turn).
                if result.content.strip():
                    for part in split_messages(result.content):
                        if is_near_duplicate(part, recorded_gm_parts):
                            continue
                        mid = db.add_message("gm", "narrative", part, turn_id)
                        messages_written += 1
                        recorded_gm_parts.append(part)
                        await _safe_emit(emit, {"event": "message",
                                                "data": {"id": mid, "role": "gm",
                                                         "kind": "narrative", "content": part}})

                # Normalize tool calls (stable ids) and build the assistant message.
                seq += len(result.tool_calls)
                normalized = []
                assistant_tool_calls = []
                for i, raw in enumerate(result.tool_calls):
                    call_id = raw.id or f"auto_{turn_id}_{seq - len(result.tool_calls) + i + 1}"
                    normalized.append((call_id, raw.name, raw.arguments))
                    assistant_tool_calls.append(
                        {"id": call_id, "type": "function",
                         "function": {"name": raw.name, "arguments": raw.arguments or "{}"}})
                llm_messages.append({"role": "assistant",
                                     "content": result.content or None,
                                     "tool_calls": assistant_tool_calls})

                if not tools_enabled:
                    # Model emitted tool calls but tools are unavailable: synthesize
                    # results so the protocol stays valid, then finish.
                    for call_id, _, _n in normalized:
                        llm_messages.append({"role": "tool", "tool_call_id": call_id,
                                             "content": "[tool calls are unavailable]"})
                    final_content = result.content or ""
                    break

                skipped_due_to_limit = False
                if tool_calls_total + len(normalized) > self.max_tool_calls:
                    tools = None
                    tools_enabled = False
                    skipped_due_to_limit = True

                db.set_turn_state("applying_changes")
                executor = ToolExecutor(self.campaign, self.image_provider, turn_id)
                batch_executed: set[str] = set()
                stop_early = False
                for call_id, name, arguments in normalized:
                    if self._cancel.is_set() or skipped_due_to_limit:
                        break
                    tool_calls_total += 1
                    if call_id in executed_ids:
                        tool_result = "[duplicate tool call ignored — already executed this turn]"
                        ok = True
                    else:
                        executed_ids.add(call_id)
                        batch_executed.add(call_id)
                        try:
                            args = json.loads(arguments) if arguments.strip() else {}
                            if not isinstance(args, dict):
                                raise ValueError("arguments must be a JSON object")
                        except (ValueError, TypeError):
                            tool_result = "Error: arguments are not valid JSON object"
                            ok = False
                            db.add_tool_call(turn_id, seq, call_id, name, arguments, tool_result, False)
                            llm_messages.append({"role": "tool", "tool_call_id": call_id,
                                                 "content": tool_result})
                            continue
                        repeat_key = hashlib.sha256(
                            f"{name}\x00{arguments}".encode()).hexdigest()[:16]
                        repeat_counts[repeat_key] = repeat_counts.get(repeat_key, 0) + 1
                        if repeat_counts[repeat_key] >= 3:
                            strikes += 1
                            tool_result = ("STOP: this exact call was already repeated twice. "
                                           "Do not repeat it. Finish the turn with your final narrative.")
                            ok = False
                        else:
                            tool_result, ok = await executor.execute(name, args)
                    db.add_tool_call(turn_id, seq, call_id, name, arguments, tool_result, ok)
                    await _safe_emit(emit, {"event": "tool",
                                            "data": {"name": name, "ok": ok,
                                                     "detail": tool_result[:200]}})
                    llm_messages.append({"role": "tool", "tool_call_id": call_id,
                                         "content": tool_result})
                    if strikes >= 2:
                        llm_messages.append({
                            "role": "user",
                            "content": "[system] Too many repeated calls. End the turn now "
                                       "with your final narrative; do not call tools."})
                        tools = None
                        tools_enabled = False
                        stop_early = True
                        break

                # Any call that was announced but not executed still needs a
                # tool result message, or the next request is protocol-invalid.
                for call_id, _, _ in normalized:
                    if call_id not in batch_executed and call_id not in executed_ids:
                        llm_messages.append({
                            "role": "tool", "tool_call_id": call_id,
                            "content": "[not executed: turn limits reached]"})
                    elif call_id not in batch_executed:
                        llm_messages.append({
                            "role": "tool", "tool_call_id": call_id,
                            "content": "[duplicate — see earlier result]"})

                db.set_turn_state("generating")
                if stop_early or skipped_due_to_limit:
                    if skipped_due_to_limit and not stop_early:
                        llm_messages.append({
                            "role": "user",
                            "content": "[system] Tool call limit for this turn is reached. "
                                       "Finish with your final narrative; do not call tools."})
                    continue
                # otherwise: loop continues for the next model iteration

            # ------------------------------------------------------------------
            if status == "complete" and final_content is None:
                status = "cancelled" if self._cancel.is_set() else "error"
                error = error or "GM produced no narrative content"

            if status == "complete" and final_content:
                for part in split_messages(final_content):
                    if is_near_duplicate(part, recorded_gm_parts):
                        continue  # re-narrated an earlier beat — keep the transcript clean
                    mid = db.add_message("gm", "narrative", part, turn_id)
                    messages_written += 1
                    recorded_gm_parts.append(part)
                    await _safe_emit(emit, {"event": "message",
                                            "data": {"id": mid, "role": "gm",
                                                     "kind": "narrative", "content": part}})

            # End-of-turn memory housekeeping: when a completed turn used no
            # tools, the model has drifted out of notebook-keeping mode. Put
            # the Memory protocol checklist in front of it once more — bounded,
            # and never allowed to break the completed turn.
            if (status == "complete" and final_content and tool_calls_total == 0
                    and tools_enabled and self.memory_pass
                    and not self._cancel.is_set()):
                db.set_turn_state("applying_changes")
                await _safe_emit(emit, {"event": "status",
                                        "data": {"state": "applying_changes",
                                                 "turn_id": turn_id}})
                hk_calls, tin, tout, seq = await self._memory_pass(
                    llm_messages, tools, turn_id, db, seq, emit)
                tool_calls_total += hk_calls
                tokens_in += tin
                tokens_out += tout
                db.set_turn_state("generating")

            if status == "error":
                db.add_message("system", "error", f"The GM turn failed: {error}", turn_id)
                await _safe_emit(emit, {"event": "error", "data": {"message": str(error)}})

            # Session summarization (a GM-side memory operation — runs while locked).
            if status == "complete":
                db.set_turn_state("applying_changes")
                try:
                    summarizer = Summarizer(self.campaign, self.provider, self.cfg)
                    await summarizer.maybe_summarize()
                except Exception:
                    pass  # summarization must never break a completed turn

            db.finish_turn(turn_id, status, error=error, tokens_in=tokens_in,
                           tokens_out=tokens_out, tool_calls=tool_calls_total,
                           iterations=iterations)
            return {"turn_id": turn_id, "status": status, "error": error,
                    "messages_written": messages_written,
                    "tool_calls": tool_calls_total, "iterations": iterations,
                    "tokens_in": tokens_in, "tokens_out": tokens_out}

        except asyncio.CancelledError:
            # Client disconnected or the server is shutting down mid-turn:
            # record the turn so it never stays 'running' (which would leave
            # the player message dangling with no explanation), then propagate.
            if turn_id is not None:
                try:
                    db.finish_turn(turn_id, "cancelled",
                                   error="Turn cancelled (client disconnected)")
                except Exception:
                    pass
            raise
        except Exception as exc:
            # Unexpected failure (anything that is not a ProviderError): clean
            # up the turn row and leave a system message so the transcript
            # explains what happened, then propagate to the stream runner.
            error = f"Turn failed: {type(exc).__name__}: {exc}"
            try:
                if turn_id is not None:
                    db.add_message("system", "error", error, turn_id)
                    db.finish_turn(turn_id, "error", error=error,
                                   tokens_in=tokens_in, tokens_out=tokens_out,
                                   tool_calls=tool_calls_total, iterations=iterations)
            except Exception:
                pass
            raise
        finally:
            db.set_turn_state("idle")
            self._cancel.clear()
            await _safe_emit(emit, {"event": "status", "data": {"state": "idle"}})

    async def _memory_pass(self, llm_messages: list[dict], tools, turn_id: int,
                           db, seq: int, emit: Emit) -> tuple[int, int, int, int]:
        """Bounded end-of-turn housekeeping for turns that used no tools.

        After the first exploratory turn the model can drift into pure
        narration and stop maintaining the notebook. This pass puts the
        Memory protocol checklist back in front of it at the exact decision
        point. Its own prose is never shown to the player — only the tool
        effects (file changes) persist. Any failure is swallowed: housekeeping
        must never break a completed turn.
        """
        hk_messages = list(llm_messages) + [
            {"role": "user", "content": MEMORY_PASS_PROMPT}]
        executor = ToolExecutor(self.campaign, self.image_provider, turn_id)
        executed: set[str] = set()
        calls = tin = tout = 0
        for _round in range(3):
            if self._cancel.is_set():
                break
            try:
                result = await self.provider.chat(hk_messages, tools=tools)
            except Exception:
                break
            tin += getattr(result, "tokens_in", 0) or 0
            tout += getattr(result, "tokens_out", 0) or 0
            if not result.tool_calls:
                break  # "NONE" (or anything else): nothing to persist, content discarded
            normalized = []
            assistant_calls = []
            for i, raw in enumerate(result.tool_calls):
                call_id = raw.id or f"mp_{turn_id}_{calls + i + 1}"
                normalized.append((call_id, raw.name, raw.arguments))
                assistant_calls.append({"id": call_id, "type": "function",
                                        "function": {"name": raw.name,
                                                     "arguments": raw.arguments or "{}"}})
            hk_messages.append({"role": "assistant",
                                "content": result.content or None,
                                "tool_calls": assistant_calls})
            for call_id, name, arguments in normalized:
                if call_id in executed:
                    tool_result, ok = "[duplicate tool call ignored]", True
                elif calls >= self.max_tool_calls:
                    tool_result, ok = "[not executed: turn limits reached]", False
                else:
                    try:
                        args = json.loads(arguments) if (arguments or "").strip() else {}
                        if not isinstance(args, dict):
                            raise ValueError("arguments must be a JSON object")
                    except (ValueError, TypeError):
                        tool_result, ok = "Error: arguments are not valid JSON object", False
                    else:
                        calls += 1
                        executed.add(call_id)
                        tool_result, ok = await executor.execute(name, args)
                seq += 1
                db.add_tool_call(turn_id, seq, call_id, name, arguments, tool_result, ok)
                await _safe_emit(emit, {"event": "tool",
                                        "data": {"name": name, "ok": ok,
                                                 "detail": tool_result[:200]}})
                hk_messages.append({"role": "tool", "tool_call_id": call_id,
                                    "content": tool_result})
        return calls, tin, tout, seq

    async def _force_final(self, llm_messages: list[dict]):
        """Last-resort call to obtain a final narrative without tools."""
        try:
            return await self.provider.chat(llm_messages, tools=None)
        except ProviderError as exc:
            return exc