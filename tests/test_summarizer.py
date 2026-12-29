"""Summarizer tests: threshold, session file creation, failure tolerance."""
from __future__ import annotations

import json

import pytest

from app.providers.base import ChatResult, ProviderError
from app.settings import DEFAULTS
from app.summarizer import Summarizer
from fakes import ScriptedProvider


def make_cfg(threshold: int) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    cfg["context"]["summarize_after_messages"] = threshold
    return cfg


async def test_below_threshold_does_nothing(campaign):
    for i in range(3):
        campaign.db.add_message("player", "narrative", f"msg {i}")
    provider = ScriptedProvider([ChatResult(content="should not be used")])
    summary = await Summarizer(campaign, provider, make_cfg(10)).maybe_summarize()
    assert summary is None
    assert not campaign.store.exists("Memories/sessions/session-001.md")


async def test_summarizes_at_threshold(campaign):
    for i in range(5):
        campaign.db.add_message("player" if i % 2 == 0 else "gm", "narrative", f"event {i}")
    provider = ScriptedProvider([ChatResult(content="They traveled north and met a fisher.")])
    summarizer = Summarizer(campaign, provider, make_cfg(4))
    summary = await summarizer.maybe_summarize()
    assert summary == "They traveled north and met a fisher."
    fr = campaign.store.read("Memories/sessions/session-001.md")
    assert fr.frontmatter["type"] == "session-summary"
    assert "fisher" in fr.body
    last = int(campaign.db.get_meta("last_summarized_message_id", 0))
    assert last == campaign.db.last_message_id()
    # running again immediately does nothing (counter reset)
    assert await summarizer.maybe_summarize() is None


async def test_empty_summary_is_not_saved(campaign):
    for i in range(4):
        campaign.db.add_message("player", "narrative", f"msg {i}")
    provider = ScriptedProvider([ChatResult(content="   ")])
    assert await Summarizer(campaign, provider, make_cfg(4)).maybe_summarize() is None
    assert not campaign.store.exists("Memories/sessions/session-001.md")


async def test_provider_error_propagates(campaign):
    for i in range(4):
        campaign.db.add_message("player", "narrative", f"msg {i}")
    provider = ScriptedProvider([ProviderError("model down", transient=False)])
    with pytest.raises(ProviderError):
        await Summarizer(campaign, provider, make_cfg(4)).maybe_summarize()
    # no pointer update on failure — will retry next time
    assert campaign.db.get_meta("last_summarized_message_id", 0) in (None, "0", 0)


async def test_session_files_number_incrementally(campaign):
    campaign.store.create("Memories/sessions/session-001.md", "old\n",
                          frontmatter={"id": "session-001", "type": "session-summary"})
    for i in range(4):
        campaign.db.add_message("player", "narrative", f"msg {i}")
    provider = ScriptedProvider([ChatResult(content="second session summary")])
    await Summarizer(campaign, provider, make_cfg(4)).maybe_summarize()
    assert campaign.store.exists("Memories/sessions/session-002.md")