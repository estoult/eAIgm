"""Tests for the coherence archivist pass: a bounded LLM reflection over campaign memory."""
from __future__ import annotations

import json

import pytest

from app.archivist import ArchivistPass
from app.providers.base import ChatResult, ToolCall
from app.providers.images import NullImageProvider
from app.turn_engine import TurnBusy
from fakes import EventCollector, ScriptedProvider


def tool_call(name, args, call_id="tc1"):
    return ToolCall(id=call_id, name=name, arguments=json.dumps(args))


def test_archivist_system_covers_the_seed_lifecycle():
    """The archivist promotes spoken seeds into canon and prunes stale ones."""
    from app.archivist import ARCHIVIST_SYSTEM
    low = ARCHIVIST_SYSTEM.lower()
    assert "journal/seeds.md" in low
    assert "promote" in low
    assert "prune" in low


async def test_archivist_sees_the_notebook_and_conversation(campaign):
    campaign.store.create("Journal/threads.md",
                          "# Threads\n\n## Old news\n\n- something happened this afternoon\n",
                          frontmatter={"id": "threads", "type": "journal"})
    campaign.db.add_message("player", "narrative", "I fixed the wrist and walked home.")
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[tool_call(
            "update_memory_file",
            {"path": "Journal/threads.md",
             "content": "## Old news\n\n- something happened (Day 1, afternoon)\n",
             "mode": "replace_section", "section_heading": "## Old news"})]),
        ChatResult(content="# Archivist report\n\nRestamped one section. Nothing else changed."),
    ])
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    collector = EventCollector()
    msgs_before = len(campaign.db.messages())
    result = await archivist.run(emit=collector)

    assert result["status"] == "complete"
    assert "Restamped one section" in result["report"]
    # the fix was applied through the validated tools
    body = campaign.store.read("Journal/threads.md").body
    assert "Day 1, afternoon" in body
    # the audit context actually contained the canon file and the conversation
    first = provider.calls[0]["messages"]
    assert first[0]["role"] == "system"
    assert "something happened this afternoon" in first[0]["content"]
    assert "Day 1" in first[0]["content"]
    assert "I fixed the wrist" in first[1]["content"]
    # no transcript pollution, lock released, changes recorded without a turn
    assert len(campaign.db.messages()) == msgs_before  # archivist writes no messages
    assert campaign.db.turn_state == "idle"
    changes = campaign.db.changes()
    assert changes and all(c["turn_id"] is None for c in changes)
    # progress events flowed to the consumer
    assert collector.of("archivist_status")
    assert collector.of("tool")


async def test_archivist_without_tool_support_reports_only(campaign):
    provider = ScriptedProvider([ChatResult(content="All coherent. No changes.")])
    provider.supports_tools = False
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    result = await archivist.run()
    assert result["status"] == "complete"
    assert result["report"] == "All coherent. No changes."
    assert result["tool_calls"] == 0
    assert campaign.db.turn_state == "idle"


async def test_archivist_rejected_while_busy(campaign):
    campaign.db.set_turn_state("generating")
    provider = ScriptedProvider([ChatResult(content="x")])
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    with pytest.raises(TurnBusy):
        await archivist.run()
    assert campaign.db.turn_state == "generating"  # untouched by the rejection
    assert provider.calls == []


async def test_archivist_caps_iterations_and_forces_a_report(campaign):
    calls = [ChatResult(content="", tool_calls=[tool_call(
        "read_memory_file", {"path": "World/premise.md"}, call_id=f"c{i}")])
        for i in range(3)]
    calls.append(ChatResult(content="Final report."))
    provider = ScriptedProvider(calls)
    archivist = ArchivistPass(campaign, provider, NullImageProvider(),
                      {"archivist": {"max_iterations": 3}})
    result = await archivist.run()
    assert result["iterations"] == 3
    assert result["tool_calls"] == 3
    assert result["report"] == "Final report."  # forced final call, tools off
    assert provider.calls[-1]["kind"] == "chat"
    assert provider.last_tools is None


async def test_archivist_cancel_before_run(campaign):
    provider = ScriptedProvider([ChatResult(content="should never be called")])
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    archivist.cancel()
    result = await archivist.run()
    assert result["status"] == "cancelled"
    assert provider.calls == []
    assert campaign.db.turn_state == "idle"


async def test_archivist_provider_error_is_reported(campaign):
    from app.providers.base import ProviderError
    provider = ScriptedProvider([ProviderError("upstream exploded")])
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    result = await archivist.run()
    assert result["status"] == "error"
    assert "upstream exploded" in result["error"]
    assert campaign.db.turn_state == "idle"


async def test_archivist_context_includes_size_watch(campaign):
    campaign.store.create("Characters/pip.md", "# Pip\n\n" + "x" * 2400,
                          frontmatter={"id": "pip", "type": "character"})
    provider = ScriptedProvider([ChatResult(content="All coherent. No changes.")])
    archivist = ArchivistPass(campaign, provider, NullImageProvider(), {})
    msgs = archivist._context()
    assert "File size watch" in msgs[0]["content"]
    assert "Characters/pip.md" in msgs[0]["content"]