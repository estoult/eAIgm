"""Context assembly tests: deterministic state, retrieval, budget enforcement."""
from __future__ import annotations

import json

from app.context_builder import ContextBuilder, estimate_tokens
from app.settings import DEFAULTS


def make_cfg(**overrides) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    for section, values in overrides.items():
        cfg[section].update(values)
    return cfg


def build(campaign, **overrides):
    return ContextBuilder(campaign, make_cfg(**overrides)).build()


def test_estimate_tokens_scales():
    assert estimate_tokens("a" * 400) == 100
    assert estimate_tokens("") >= 1


def test_build_includes_deterministic_state(campaign):
    messages, report = build(campaign)
    assert messages[0]["role"] == "system"
    system = messages[0]["content"]
    assert "Campaign premise" in system
    assert "melancholic fantasy" in system
    assert "Your player character" in system
    assert "Aria" in system
    assert "Active quests" in system
    assert "Skill catalog" in system
    assert "slow-narrative-pacing" in system
    assert "Never play the player" in system or "NEVER play the player" in system
    assert report.budget > 0


def test_conversation_mapping_and_system_exclusion(campaign):
    db = campaign.db
    db.add_message("player", "narrative", "I look around.")
    db.add_message("gm", "narrative", "The room is quiet.")
    db.add_message("system", "error", "internal note")
    messages, _ = build(campaign)
    conv = messages[1:]
    assert [m["role"] for m in conv] == ["user", "assistant"]
    assert all(m["content"] != "internal note" for m in conv)
    assert conv[-1]["role"] == "assistant"


def test_quest_status_filtering(campaign):
    campaign.store.create("Quests/active-q.md", "# Active Quest\n",
                          frontmatter={"id": "qa", "type": "quest", "name": "Active Quest",
                                       "status": "active"})
    campaign.store.create("Quests/done-q.md", "# Done Quest\n",
                          frontmatter={"id": "qd", "type": "quest", "name": "Done Quest",
                                       "status": "completed"})
    messages, report = build(campaign)
    system = messages[0]["content"]
    assert "Active Quest" in system
    assert "Done Quest" not in system


def test_inventory_owner_filtering(campaign):
    campaign.store.create("Items/sword.md", "# Rusty Sword\n",
                          frontmatter={"id": "sword", "type": "item", "name": "Rusty Sword",
                                       "quantity": 1, "owner": "player"})
    campaign.store.create("Items/anchor.md", "# Ship Anchor\n",
                          frontmatter={"id": "anchor", "type": "item", "name": "Ship Anchor",
                                       "quantity": 1, "owner": "npc-blacksmith"})
    messages, _ = build(campaign)
    system = messages[0]["content"]
    assert "Rusty Sword" in system
    assert "Ship Anchor" not in system


def test_current_location_included(campaign):
    campaign.store.create("Places/inn.md", "# Inn\n\nA roadside inn.\n",
                          frontmatter={"id": "inn", "type": "place", "name": "The Crooked Antler"})
    campaign.set_current_location("Places/inn.md")
    messages, report = build(campaign)
    system = messages[0]["content"]
    assert "Current location: The Crooked Antler (Places/inn.md)" in system
    assert "A roadside inn." in system
    assert "Places/inn.md" in report.included_files


def test_retrieval_pulls_relevant_file(campaign):
    campaign.store.create("Places/lighthouse.md",
                          "# The Lighthouse\n\nA broken lighthouse on the headland. Its lamp never shines.\n",
                          frontmatter={"id": "lighthouse", "type": "place", "name": "Lighthouse"})
    campaign.db.add_message("player", "narrative", "I climb the lighthouse stairs carefully.")
    messages, report = build(campaign)
    assert "Places/lighthouse.md" in report.retrieved_files
    assert "Relevant memories" in messages[0]["content"]


def test_budget_trims_oldest_conversation_but_keeps_system(campaign):
    for i in range(30):
        campaign.db.add_message("player" if i % 2 == 0 else "gm", "narrative",
                                f"Message number {i} " + "filler words " * 10)
    messages, report = build(campaign,
                             llm={"context_budget": 400},
                             context={"recent_messages_min": 4, "response_reserve": 50})
    conv = messages[1:]
    assert len(conv) == 4  # trimmed down to the minimum
    assert report.trimmed_messages == 26
    assert report.estimated_tokens > 0
    # system instructions are never trimmed
    assert "NEVER play the player" in messages[0]["content"]
    # the most recent messages survive
    assert conv[-1]["content"].endswith("filler words " * 10)
    assert "Message number 29" in conv[-1]["content"]


def test_session_summaries_included(campaign):
    campaign.store.create("Memories/sessions/session-001.md",
                          "## Session 1\n\nThey met in the inn.\n",
                          frontmatter={"id": "session-001", "type": "session-summary"})
    messages, _ = build(campaign)
    system = messages[0]["content"]
    assert "Previous sessions" in system
    assert "They met in the inn." in system


def test_threads_included(campaign):
    campaign.store.create("Journal/threads.md", "# Threads\n\n- Who sealed the letter?\n",
                          frontmatter={"id": "threads", "type": "journal"})
    messages, _ = build(campaign)
    assert "Who sealed the letter?" in messages[0]["content"]


def test_narration_voice_second_person():
    from app.context_builder import CORE_INSTRUCTIONS
    assert "# Narration voice" in CORE_INSTRUCTIONS
    assert "second person" in CORE_INSTRUCTIONS
    assert "by name or in the third person" in CORE_INSTRUCTIONS


def test_narrator_role_is_read_only(campaign):
    messages, _ = build(campaign)
    system = messages[0]["content"]
    assert "narrator (read-only)" in system
    assert "NEVER edit files" in system
    assert "the archivist" in system
    # the old end-of-turn write checklist is gone — the archivist owns memory now
    assert "Memory protocol" not in system


def test_state_reminders_on_fresh_campaign(campaign):
    from app.context_builder import state_reminders
    reminders = state_reminders(campaign, campaign.store)
    assert any("current_location is NOT SET" in r for r in reminders)
    assert any("Places/ has no files yet" in r for r in reminders)
    assert any("Journal/threads.md does not exist yet" in r for r in reminders)

    system = build(campaign)[0][0]["content"]
    assert "State reminders" in system
    assert "current_location is NOT SET" in system


def test_state_reminders_clear_when_world_recorded(campaign):
    from app.context_builder import state_reminders
    campaign.store.create("Places/the-gilded-owl.md", "A tavern.\n",
                          frontmatter={"id": "the-gilded-owl", "type": "place",
                                       "name": "The Gilded Owl"})
    campaign.store.create("Journal/threads.md", "Open questions.\n",
                          frontmatter={"id": "threads", "type": "journal"})
    campaign.set_current_location("Places/the-gilded-owl.md")

    assert state_reminders(campaign, campaign.store) == []
    system = build(campaign)[0][0]["content"]
    assert "State reminders" not in system


def test_state_reminder_missing_location_file(campaign):
    from app.context_builder import state_reminders
    campaign.set_current_location("Places/nowhere.md")
    reminders = state_reminders(campaign, campaign.store)
    assert any("missing file" in r for r in reminders)


# ------------------------------------------------------------------ calendar

def test_day_and_todo_in_deterministic_state(campaign):
    campaign.store.create("Journal/todo.md",
                          "# To-do\n\n- [ ] Go to the market during the day\n",
                          frontmatter={"id": "todo", "type": "journal", "name": "To-do"})
    messages, report = build(campaign)
    system = messages[0]["content"]
    assert "## Calendar" in system
    assert "Day 1" in system
    assert "Go to the market during the day" in system
    assert "Journal/todo.md" in report.included_files


def test_calendar_instructions_present():
    from app.context_builder import CORE_INSTRUCTIONS
    assert "# Calendar & time" in CORE_INSTRUCTIONS
    assert "the archivist advances the calendar" in CORE_INSTRUCTIONS
    assert "Day N" in CORE_INSTRUCTIONS
    assert "night is one day" in CORE_INSTRUCTIONS
    # the narrator narrates time; it no longer calls advance_day itself
    assert "advance_day" not in CORE_INSTRUCTIONS


def test_protocol_covers_todo_items_and_calendar(campaign):
    system = build(campaign)[0][0]["content"]
    assert "Journal/todo.md" in system
    assert "- [ ]" in system
    # time is narrated by the GM and recorded by the archivist
    assert "the archivist advances the calendar" in system


def test_state_reminder_when_day_missing(campaign):
    from app import frontmatter as fm_mod
    from app.context_builder import state_reminders
    content = campaign.store.read("campaign.md").content
    campaign.store.write("campaign.md", fm_mod.update_frontmatter(content, {}, ["day"]))
    reminders = state_reminders(campaign, campaign.store)
    assert any("day" in r for r in reminders)


# ------------------------------------------------------------- size limits

def test_file_size_watch_empty_when_under(campaign):
    from app.context_builder import file_size_watch
    assert file_size_watch(campaign.store) == []


def test_file_size_watch_and_state_section(campaign):
    from app.context_builder import file_size_watch
    campaign.store.create("Characters/pip.md", "# Pip\n\n" + "x" * 1950 + "\n",
                          frontmatter={"id": "pip", "type": "character", "name": "Pip"})
    watch = file_size_watch(campaign.store)
    assert any(w["path"] == "Characters/pip.md" and w["pct"] >= 90 for w in watch)
    system = build(campaign)[0][0]["content"]
    assert "File size watch" in system
    assert "Characters/pip.md" in system


def test_state_reminders_never_instruct_writes(campaign):
    """The narrator is read-only — state reminders inform, they never tell it to
    create/update/sanitize files. Memory upkeep is the archivist's job now."""
    from app.context_builder import state_reminders
    campaign.store.create("Characters/pip.md", "# Pip\n\n" + "x" * 2400,
                          frontmatter={"id": "pip", "type": "character"})
    reminders = state_reminders(campaign, campaign.store)
    assert not any("sanitize" in r.lower() for r in reminders)
    assert not any("set_frontmatter" in r for r in reminders)


def test_narrator_has_no_file_size_rule():
    # file-size sanitizing moved to the archivist; the read-only narrator has none
    from app.context_builder import CORE_INSTRUCTIONS
    assert "FILE SIZE" not in CORE_INSTRUCTIONS


def test_protocol_forbids_renarration():
    from app.context_builder import CORE_INSTRUCTIONS
    assert "Never re-narrate" in CORE_INSTRUCTIONS


def test_protocol_has_story_momentum_section():
    from app.context_builder import CORE_INSTRUCTIONS
    assert "Story momentum" in CORE_INSTRUCTIONS
    assert "The world does not wait for the player" in CORE_INSTRUCTIONS


def test_narrator_narrates_location_for_the_archivist():
    """The turn-15 failure: the GM narrated Kaede walking home but never set
    current_location. The narrator is read-only now — it narrates where the
    scene settles, and the archivist records the location."""
    from app.context_builder import CORE_INSTRUCTIONS
    assert "narrate where the scene ends up" in CORE_INSTRUCTIONS


def test_protocol_ends_on_scene_closure_not_a_new_scene():
    from app.context_builder import CORE_INSTRUCTIONS
    assert "Close the scene you are in" in CORE_INSTRUCTIONS
    assert "do not open the next one" in CORE_INSTRUCTIONS


def test_protocol_guarantees_a_window_of_action():
    """The passive-player dead-end fix: a turn must never close on pure
    atmosphere with nothing for the player to seize."""
    from app.context_builder import CORE_INSTRUCTIONS
    assert "window of action" in CORE_INSTRUCTIONS
    assert "closed door with no handle" in CORE_INSTRUCTIONS
    assert "passive player must never face an empty field" in CORE_INSTRUCTIONS
    assert "quiet scene is still a scene with an opening" in CORE_INSTRUCTIONS


def test_story_seeds_section_present():
    """The narrator's one writable file is the story-seeds staging ground."""
    from app.context_builder import CORE_INSTRUCTIONS
    assert "# Story seeds" in CORE_INSTRUCTIONS
    assert "Journal/seeds.md" in CORE_INSTRUCTIONS
    assert "write_seeds" in CORE_INSTRUCTIONS