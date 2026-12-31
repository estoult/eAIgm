"""Turn orchestration tests with scripted providers (no network)."""
from __future__ import annotations

import asyncio
import contextlib
import json

import pytest

from fakes import EventCollector, ScriptedProvider
from app.providers.base import ChatResult, ProviderError, ToolCall
from app.settings import DEFAULTS
from app.turn_engine import TurnEngine, TurnBusy, split_messages


def make_cfg(**overrides) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    cfg["turn"]["retry_delay"] = 0.0
    cfg["context"]["summarize_after_messages"] = 1000  # quiet by default
    for section, values in overrides.items():
        cfg[section].update(values)
    return cfg


def engine(campaign, results, cfg=None, provider=None, image_provider=None):
    return TurnEngine(campaign, cfg or make_cfg(),
                      provider or ScriptedProvider(results), image_provider)


# ---------------------------------------------------------------- split_messages

def test_split_messages_on_hr():
    assert split_messages("First beat.\n\n---\n\nSecond beat.") == ["First beat.", "Second beat."]
    assert split_messages("Just one.") == ["Just one."]
    assert split_messages("---\n\n---") == []
    assert split_messages("a\n---\nb\n---\nc") == ["a", "b", "c"]


# ------------------------------------------------- failure & cancellation hygiene

async def test_unexpected_error_finishes_turn(campaign):
    """A non-ProviderError crash must not leave the turn row 'running'."""
    class ExplodingProvider(ScriptedProvider):
        async def stream_chat(self, messages, **kw):
            raise RuntimeError("boom")

    eng = TurnEngine(campaign, make_cfg(), ExplodingProvider([]), None)
    with pytest.raises(RuntimeError):
        await eng.run("I ring the bell.")
    turns = campaign.db.conn.execute("SELECT * FROM turns").fetchall()
    assert len(turns) == 1
    assert turns[0]["status"] == "error"
    assert "boom" in (turns[0]["error"] or "")
    msgs = campaign.db.messages()
    assert any(m["role"] == "system" and m["kind"] == "error" for m in msgs)
    assert campaign.db.turn_state == "idle"


async def test_cancelled_task_marks_turn_cancelled(campaign):
    """Client disconnect mid-turn: the turn is recorded as cancelled, not stuck."""
    class HangingProvider(ScriptedProvider):
        async def stream_chat(self, messages, **kw):
            await asyncio.Event().wait()  # never returns

    eng = TurnEngine(campaign, make_cfg(), HangingProvider([]), None)
    task = asyncio.create_task(eng.run("I ring the bell."))
    await asyncio.sleep(0.05)  # let the turn reach the provider call
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    turns = campaign.db.conn.execute("SELECT * FROM turns").fetchall()
    assert turns[0]["status"] == "cancelled"
    assert campaign.db.turn_state == "idle"


async def test_retry_runs_existing_player_message(campaign):
    """player_msg_id re-answers a stored message without duplicating it."""
    mid = campaign.db.add_message("player", "narrative", "I ring the bell again.")
    old_turn = campaign.db.create_turn(model="x", player_message_id=mid)
    campaign.db.finish_turn(old_turn, "interrupted", error="crash")
    eng = engine(campaign, [ChatResult(content="The bell answers."),
                            ChatResult(content="NONE")])  # 2nd = memory pass
    result = await eng.run(player_msg_id=mid)
    assert result["status"] == "complete"
    msgs = campaign.db.messages()
    assert [m["role"] for m in msgs] == ["player", "gm"]
    assert result["turn_id"] != old_turn
    turns = campaign.db.conn.execute("SELECT * FROM turns ORDER BY id").fetchall()
    assert [t["status"] for t in turns] == ["interrupted", "complete"]
    assert turns[1]["player_message_id"] == mid


# ---------------------------------------------------------------- happy paths

async def test_simple_turn_persists_player_and_gm(campaign):
    eng = engine(campaign, [ChatResult(content="The inn falls silent as you enter."),
                            ChatResult(content="NONE")])  # 2nd = memory pass
    events = EventCollector()
    result = await eng.run("I push the door open and step inside.", emit=events)
    assert result["status"] == "complete"
    assert result["messages_written"] == 1
    msgs = campaign.db.messages()
    assert [m["role"] for m in msgs] == ["player", "gm"]
    assert msgs[-1]["content"] == "The inn falls silent as you enter."
    turn = campaign.db.get_turn(result["turn_id"])
    assert turn["status"] == "complete"
    assert campaign.db.turn_state == "idle"
    # streaming events
    assert any(e["event"] == "delta" for e in events.events)
    assert any(e["event"] == "message" for e in events.events)
    assert events.of("status")[-1]["state"] == "idle"


async def test_multiple_messages_in_one_turn(campaign):
    content = "Dust motes drift in the light.\n\n---\n\n\"You're the new cartographer?\" the innkeeper asks."
    eng = engine(campaign, [ChatResult(content=content), ChatResult(content="NONE")])
    result = await eng.run("I look at the innkeeper.")
    assert result["messages_written"] == 2
    gm_msgs = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert len(gm_msgs) == 2
    assert gm_msgs[1]["content"].startswith('"You\'re the new cartographer?"')


async def test_campaign_state_survives_restart(campaign, service):
    eng = engine(campaign, [ChatResult(content="A long conversation unfolds about the weather."),
                            ChatResult(content="NONE")])
    await eng.run("I ask about the weather.")
    slug = campaign.slug
    campaign.close()

    reopened = service.open(slug)
    msgs = reopened.db.messages()
    assert [m["role"] for m in msgs] == ["player", "gm"]
    eng2 = engine(reopened, [ChatResult(content="And so the road continues."),
                             ChatResult(content="NONE")])
    result = await eng2.run("I wish her well and leave.")
    assert result["status"] == "complete"
    assert len(reopened.db.messages()) == 4
    reopened.close()


# ---------------------------------------------------------------- tool flows

async def test_tool_call_then_final_response(campaign):
    tc = ToolCall(id="c1", name="read_memory_file",
                  arguments=json.dumps({"path": "World/premise.md"}))
    provider = ScriptedProvider([ChatResult(content="", tool_calls=[tc]),
                                 ChatResult(content="The premise settles in my narration.")])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("What do we know about this place?")
    assert result["status"] == "complete"
    assert result["tool_calls"] == 1
    rows = campaign.db.tool_calls_for_turn(result["turn_id"])
    assert len(rows) == 1
    assert rows[0]["name"] == "read_memory_file" and rows[0]["ok"] == 1
    # the second model call saw the assistant tool call + tool result
    second_call = provider.calls[1]["messages"]
    roles = [m["role"] for m in second_call]
    assert "assistant" in roles and "tool" in roles
    tool_msg = [m for m in second_call if m["role"] == "tool"][0]
    assert "melancholic fantasy" in tool_msg["content"]
    # only the final content became transcript messages
    gm_msgs = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert len(gm_msgs) == 1


async def test_tool_creates_memory_file(campaign):
    tc = ToolCall(id="c1", name="create_memory_file", arguments=json.dumps({
        "path": "Characters/baker.md",
        "content": "# The Baker\n\nFlour on her apron, sharper eyes than she lets on.\n",
        "frontmatter": {"type": "character", "name": "The Baker"}}))
    provider = ScriptedProvider([ChatResult(content="", tool_calls=[tc]),
                                 ChatResult(content="The baker watches you cut the loaf.")])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I buy bread and ask the baker about strangers.")
    assert result["status"] == "complete"
    assert campaign.store.exists("Characters/baker.md")
    # and the character is retrievable in a later turn's context
    from app.context_builder import ContextBuilder
    messages, _ = ContextBuilder(campaign, make_cfg()).build()
    assert "baker" in json.dumps(messages[0]).lower()


async def test_unknown_tool_reports_error_and_continues(campaign):
    tc = ToolCall(id="c1", name="launch_missiles", arguments="{}")
    provider = ScriptedProvider([ChatResult(content="", tool_calls=[tc]),
                                 ChatResult(content="Back to the story.")])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I do something odd.")
    assert result["status"] == "complete"
    rows = campaign.db.tool_calls_for_turn(result["turn_id"])
    assert rows[0]["ok"] == 0
    assert "Unknown tool" in rows[0]["result"]


async def test_duplicate_call_id_not_reexecuted(campaign):
    campaign.store.create("Notes.md", "# Notes\n", frontmatter={"id": "notes"})
    tc1 = ToolCall(id="same-id", name="read_memory_file",
                   arguments=json.dumps({"path": "Notes.md"}))
    tc2 = ToolCall(id="same-id", name="delete_memory_file",
                   arguments=json.dumps({"path": "Notes.md", "confirm": True}))
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[tc1, tc2]),  # same turn, duplicate id
        ChatResult(content="done"),
    ])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("x")
    assert result["status"] == "complete"
    assert campaign.store.exists("Notes.md")  # delete never ran under the dup id
    rows = campaign.db.tool_calls_for_turn(result["turn_id"])
    assert len(rows) == 2
    assert rows[0]["ok"] == 1
    assert "duplicate" in rows[1]["result"]


async def test_repeated_identical_calls_are_stopped(campaign):
    args = json.dumps({"path": "World/premise.md"})
    tcs = [ToolCall(id=f"c{i}", name="read_memory_file", arguments=args) for i in range(1, 5)]
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[tcs[0]]),
        ChatResult(content="", tool_calls=[tcs[1]]),
        ChatResult(content="", tool_calls=[tcs[2]]),
        ChatResult(content="", tool_calls=[tcs[3]]),
        ChatResult(content="The turn ends here."),
    ])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("Keep reading the same file forever.")
    assert result["status"] == "complete"
    rows = campaign.db.tool_calls_for_turn(result["turn_id"])
    assert any("STOP" in (r["result"] or "") for r in rows)
    assert len(rows) <= 4  # the loop was broken, not infinite


async def test_max_iterations_forces_final(campaign):
    args_a = json.dumps({"path": "World/premise.md"})
    args_b = json.dumps({"query": "lighthouse"})
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[ToolCall(id="a1", name="read_memory_file", arguments=args_a)]),
        ChatResult(content="", tool_calls=[ToolCall(id="b1", name="search_memory_files", arguments=args_b)]),
        ChatResult(content="Forced final narration."),
    ])
    eng = engine(campaign, [], provider=provider, cfg=make_cfg(turn={"max_iterations": 2}))
    result = await eng.run("go")
    assert result["status"] == "complete"
    gm = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert gm[-1]["content"] == "Forced final narration."


async def test_tool_limit_forces_final(campaign):
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[ToolCall(id=f"x{i}", name="list_memory_files",
                                                    arguments="{}") for i in range(30)]),
        ChatResult(content="Enough tools for one lifetime."),
    ])
    eng = engine(campaign, [], provider=provider,
                 cfg=make_cfg(turn={"max_tool_calls": 5}))
    result = await eng.run("spam tools")
    assert result["status"] == "complete"
    assert result["tool_calls"] <= 35
    gm = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert gm[-1]["content"] == "Enough tools for one lifetime."


# ---------------------------------------------------------------- memory pass

async def test_memory_pass_covers_drifted_turn(campaign):
    """A completed turn with zero tool calls gets the housekeeping pass."""
    tc = ToolCall(id="mp1", name="create_memory_file", arguments=json.dumps({
        "path": "Places/the-drowned-anchor.md",
        "content": "# The Drowned Anchor\n\nA tavern with a stubborn stove.\n",
        "frontmatter": {"type": "place", "name": "The Drowned Anchor"}}))
    provider = ScriptedProvider([
        ChatResult(content="You enter the tavern and order wine."),  # main narration
        ChatResult(content="", tool_calls=[tc]),                     # memory pass
        ChatResult(content="NONE"),                                  # pass finished
    ])
    eng = engine(campaign, [], provider=provider)
    events = EventCollector()
    result = await eng.run("I enter the tavern.", emit=events)
    assert result["status"] == "complete"
    assert result["tool_calls"] == 1
    assert campaign.store.exists("Places/the-drowned-anchor.md")
    # the pass prose never reaches the transcript — only the narration does
    gm_msgs = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert [m["content"] for m in gm_msgs] == ["You enter the tavern and order wine."]
    # the pass prompt was actually sent as the last user message of the
    # first housekeeping call (calls[1]; calls[0] is the main narration stream)
    first_hk_call = provider.calls[1]["messages"]
    assert first_hk_call[-1]["role"] == "user"
    assert "end-of-turn memory check" in first_hk_call[-1]["content"]
    # UI saw the housekeeping state and the tool event
    assert any(e["data"].get("state") == "applying_changes"
               for e in events.events if e["event"] == "status")
    assert events.of("tool")[0]["name"] == "create_memory_file"


async def test_memory_pass_skipped_when_tools_used(campaign):
    tc = ToolCall(id="c1", name="read_memory_file",
                  arguments=json.dumps({"path": "World/premise.md"}))
    provider = ScriptedProvider([ChatResult(content="", tool_calls=[tc]),
                                 ChatResult(content="Narration after the tool.")])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("What do we know?")
    assert result["tool_calls"] == 1
    assert len(provider.calls) == 2  # no extra housekeeping call


async def test_memory_pass_none_is_cheap_and_invisible(campaign):
    provider = ScriptedProvider([ChatResult(content="Quiet night."),
                                 ChatResult(content="NONE")])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I sleep.")
    assert result["status"] == "complete"
    assert result["tool_calls"] == 0
    assert [m["content"] for m in campaign.db.messages() if m["role"] == "gm"] == ["Quiet night."]


async def test_memory_pass_failure_never_breaks_turn(campaign):
    provider = ScriptedProvider([ChatResult(content="The road goes on."),
                                 ProviderError("housekeeping exploded", transient=False)])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I walk.")
    assert result["status"] == "complete"
    assert [m["content"] for m in campaign.db.messages() if m["role"] == "gm"] == ["The road goes on."]


async def test_memory_pass_respects_config_toggle(campaign):
    tc = ToolCall(id="mp1", name="create_memory_file", arguments=json.dumps({
        "path": "Places/x.md", "content": "x",
        "frontmatter": {"type": "place", "name": "X"}}))
    provider = ScriptedProvider([ChatResult(content="narration"),
                                 ChatResult(content="", tool_calls=[tc])])
    eng = engine(campaign, [], provider=provider,
                 cfg=make_cfg(turn={"memory_pass": False}))
    result = await eng.run("x")
    assert len(provider.calls) == 1  # no housekeeping call at all
    assert not campaign.store.exists("Places/x.md")


async def test_memory_pass_tools_are_audited(campaign):
    tc = ToolCall(id="mp1", name="create_memory_file", arguments=json.dumps({
        "path": "Journal/threads.md", "content": "- The unexplained tally.\n",
        "frontmatter": {"id": "threads", "type": "journal"}}))
    provider = ScriptedProvider([
        ChatResult(content="You notice the ledger."),
        ChatResult(content="", tool_calls=[tc]),
        ChatResult(content="NONE"),
    ])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I inspect the ledger.")
    rows = campaign.db.tool_calls_for_turn(result["turn_id"])
    assert len(rows) == 1
    assert rows[0]["name"] == "create_memory_file" and rows[0]["ok"] == 1
    assert campaign.store.exists("Journal/threads.md")


# ---------------------------------------------------------------- failures & recovery

async def test_transient_error_retries(campaign):
    provider = ScriptedProvider([
        ProviderError("connection dropped", transient=True),
        ChatResult(content="Recovered mid-turn."),
        ChatResult(content="NONE"),
    ])
    eng = engine(campaign, [], provider=provider,
                 cfg=make_cfg(turn={"retry_delay": 0.0}))
    events = EventCollector()
    result = await eng.run("hello", emit=events)
    assert result["status"] == "complete"
    assert any(e["data"]["state"] == "error_recovery" for e in events.events if e["event"] == "status")
    assert [m["content"] for m in campaign.db.messages() if m["role"] == "gm"] == ["Recovered mid-turn."]


async def test_fatal_error_is_reported_without_losing_state(campaign):
    eng = engine(campaign, [ProviderError("model exploded", transient=False)])
    events = EventCollector()
    result = await eng.run("I say hello.", emit=events)
    assert result["status"] == "error"
    assert "model exploded" in (result["error"] or "")
    msgs = campaign.db.messages()
    assert msgs[0]["role"] == "player"          # committed player message survives
    assert any(m["role"] == "system" and m["kind"] == "error" for m in msgs)
    assert campaign.db.turn_state == "idle"     # lock released
    assert any(e["event"] == "error" for e in events.events)


async def test_turn_busy_rejected(campaign):
    campaign.db.set_turn_state("generating")
    eng = engine(campaign, [ChatResult(content="x")])
    with pytest.raises(TurnBusy):
        await eng.run("while busy")
    assert campaign.db.turn_state == "generating"  # not clobbered
    campaign.db.set_turn_state("idle")


async def test_cancel_during_turn(campaign):
    eng = engine(campaign, [ChatResult(content="should not get here")])

    async def cancel_on_first_status(event):
        if event["event"] == "status" and event["data"].get("state") == "generating":
            eng.cancel()

    result = await eng.run("I hesitate.", emit=cancel_on_first_status)
    assert result["status"] == "cancelled"
    msgs = campaign.db.messages()
    assert msgs[0]["role"] == "player"
    assert not [m for m in msgs if m["role"] == "gm"]
    assert campaign.db.turn_state == "idle"


async def test_tools_disabled_provider_still_narrates(campaign):
    provider = ScriptedProvider([ChatResult(content="Pure narrative, no tools.")])
    provider.supports_tools = False
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I listen.")
    assert result["status"] == "complete"
    assert provider.last_tools is None
    assert [m["content"] for m in campaign.db.messages() if m["role"] == "gm"] == ["Pure narrative, no tools."]


async def test_summarization_runs_after_turn(campaign):
    provider = ScriptedProvider([
        ChatResult(content="The session winds down."),
        ChatResult(content="NONE"),                              # memory pass
        ChatResult(content="A summary of everything so far."),  # for the summarizer
    ])
    eng = engine(campaign, [], provider=provider,
                 cfg=make_cfg(context={"summarize_after_messages": 2}))
    result = await eng.run("I settle in for the night.")
    assert result["status"] == "complete"
    assert campaign.store.exists("Memories/sessions/session-001.md")
    assert int(campaign.db.get_meta("last_summarized_message_id", 0)) > 0


async def test_interrupted_turn_recovery_on_open(campaign, service):
    # simulate a crash mid-turn
    campaign.db.set_turn_state("generating")
    campaign.db.create_turn(model="m")
    campaign.db.add_message("player", "narrative", "before the crash")
    slug = campaign.slug
    campaign.close()

    n = service.recover_all()
    assert n >= 1
    reopened = service.open(slug)
    assert reopened.db.turn_state == "idle"
    turns = reopened.db.conn.execute("SELECT status FROM turns").fetchall()
    assert all(t["status"] in ("complete", "interrupted", "error", "cancelled") for t in turns)
    assert [m["content"] for m in reopened.db.messages()] == ["before the crash"]
    reopened.close()


# ------------------------------------------------------------- re-narration guard

DUP_MID = ("You keep one eye on the street while you work the counter, listening to the shop settle "
           "into its morning rhythm. Beyond the glass, Millbrook stirs: a cart rattles loose cobbles, "
           "the bakery chimney breathes its first warm breath, and a gull argues with a fisherman's "
           "crate on the quay. The bell above the door has not rung yet.")
DUP_FINAL = ("You keep one eye on the street as the morning wears on, listening to the shop settle into "
             "its rhythm. Beyond the glass, Millbrook stirs: a cart rattles over cobbles, the bakery "
             "chimney breathes its first warm breath, and a gull argues with a fisherman's crate. "
             "The bell above the door has not rung yet, and nobody has come in.")
FINAL_DIFFERENT = ("The baker looks up from the counter, wraps the loaf in paper with brisk efficiency, "
                   "and sends you on your way with a quiet warning about strangers on the road.")


def test_is_near_duplicate_thresholds():
    from app.turn_engine import is_near_duplicate
    assert is_near_duplicate(DUP_FINAL, [DUP_MID])          # paraphrase of the same scene
    assert not is_near_duplicate(FINAL_DIFFERENT, [DUP_MID])  # genuinely new narration
    assert not is_near_duplicate(FINAL_DIFFERENT, [])
    # short beats are exempt — brief messages naturally share words
    assert not is_near_duplicate("The door chimes softly again. Nobody yet.",
                                 ["The door chimes softly. Nobody yet."])


async def test_final_renarration_of_midturn_beat_is_not_persisted(campaign):
    """A model that re-narrates a beat it already wrote (alongside a tool call)
    must not land the same scene in the transcript a second time."""
    tc = ToolCall(id="c1", name="read_memory_file",
                  arguments=json.dumps({"path": "World/premise.md"}))
    provider = ScriptedProvider([ChatResult(content=DUP_MID, tool_calls=[tc]),
                                 ChatResult(content=DUP_FINAL)])
    eng = engine(campaign, [], provider=provider)
    events = EventCollector()
    result = await eng.run("I wait at the counter.", emit=events)
    assert result["status"] == "complete"
    gm = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert [m["content"] for m in gm] == [DUP_MID]
    assert result["messages_written"] == 1
    assert not any(e["event"] == "message" and e["data"]["content"] == DUP_FINAL
                   for e in events.events)


async def test_legitimate_final_after_tool_beat_is_persisted(campaign):
    """Genuinely new final narration after a tool step is kept."""
    tc = ToolCall(id="c1", name="read_memory_file",
                  arguments=json.dumps({"path": "World/premise.md"}))
    provider = ScriptedProvider([ChatResult(content=DUP_MID, tool_calls=[tc]),
                                 ChatResult(content=FINAL_DIFFERENT)])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I ask about the road.")
    assert result["status"] == "complete"
    gm = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert [m["content"] for m in gm] == [DUP_MID, FINAL_DIFFERENT]
    assert result["messages_written"] == 2


# Real-save shape (turn 13): a short final message FULLY CONTAINED in a longer
# mid-turn message. Jaccard (÷ union) was blind to this — a 227-char message
# fully contained in a 1431-char one scored only 0.23 — so containment (÷ min)
# is the metric. Fixtures calibrated on real data: subset=1.00, paraphrase=0.90,
# continuation≈0.39, new=0.28; threshold 0.7.
SUBSET_SHORT = ("The clerk looks up from his ledger as you approach. His quill pauses mid-stroke. "
                "The Green Mortar, he says, in the tone of a man who has just been interrupted from a very "
                "important count. What is it this time?")
SUBSET_LONG = ("You push through the heavy double doors into the main hall, and the noise hits you first: "
               "the general roar of a dozen conversations, the clatter of dice, the occasional thud of a "
               "boot on a table. The smell is leather, ale, and something faintly metallic you have long "
               "since decided not to think about. The clerk's desk is to the left, behind a half-wall of "
               "dark wood. You know the man who sits there by the posture: the way he sits very straight, "
               "the way his ink is always freshly stoppered, the way he looks at you as if you have "
               "personally owed him money since birth. " + SUBSET_SHORT)
CONTINUATION = ("Behind him, the hall carries on with dice hitting wood, a laugh from the far tables, and the "
                "thud of a boot propped on a bench. The clerk himself does not move to help; he waits, pen "
                "hovering, as if whatever you are about to say can be filed under interruption and dealt with later.")


def test_is_near_duplicate_catches_subset_rerenation():
    from app.turn_engine import is_near_duplicate
    assert is_near_duplicate(SUBSET_SHORT, [SUBSET_LONG])        # containment 1.00 → drop
    assert not is_near_duplicate(CONTINUATION, [SUBSET_LONG])    # genuine continuation → keep


async def test_subset_rerenation_after_tool_beat_is_not_persisted(campaign):
    """The turn-13 bug: a short final message repeating a longer mid-turn beat
    must not land in the transcript a second time."""
    tc = ToolCall(id="c1", name="read_memory_file",
                  arguments=json.dumps({"path": "World/premise.md"}))
    provider = ScriptedProvider([ChatResult(content=SUBSET_LONG, tool_calls=[tc]),
                                 ChatResult(content=SUBSET_SHORT)])
    eng = engine(campaign, [], provider=provider)
    result = await eng.run("I approach the clerk's desk.")
    assert result["status"] == "complete"
    gm = [m for m in campaign.db.messages() if m["role"] == "gm"]
    assert [m["content"] for m in gm] == [SUBSET_LONG]