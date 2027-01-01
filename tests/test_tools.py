"""Tests for the GM tool registry: validation, confinement, skills, images."""
from __future__ import annotations

import json

import pytest

from app.providers.base import ImageProvider
from app.providers.images import NullImageProvider
from app.tools import TOOL_NAMES, TOOLS, ToolExecutor


class FakeImageProvider(ImageProvider):
    available = True
    name = "fake-images"
    model = "fake-img-1"

    def __init__(self):
        self.calls = []

    async def generate(self, prompt, size="1024x1024"):
        self.calls.append((prompt, size))
        return b"\x89PNG-fake-image-bytes"


@pytest.fixture
def executor(campaign):
    return ToolExecutor(campaign, NullImageProvider())


async def call(executor, tool_name, **args):
    return await executor.execute(tool_name, args)


# ------------------------------------------------------------------ registry

def test_every_tool_has_a_handler():
    for tool in TOOLS:
        name = tool["function"]["name"]
        assert name in TOOL_NAMES
        assert hasattr(ToolExecutor, "_tool_" + name), name
        params = tool["function"]["parameters"]
        assert params["type"] == "object"


async def test_unknown_tool(executor):
    result, ok = await call(executor, "launch_missiles")
    assert not ok
    assert "Unknown tool" in result


async def test_missing_required_argument(executor):
    result, ok = await call(executor, "read_memory_file")
    assert not ok
    assert "missing required argument" in result


# ------------------------------------------------------------------ read/list

async def test_read_memory_file_includes_hash(executor, campaign):
    result, ok = await call(executor, "read_memory_file", path="World/premise.md")
    assert ok
    assert "FILE: World/premise.md" in result
    assert "HASH: " in result
    assert "melancholic fantasy" in result


async def test_path_traversal_rejected(executor):
    result, ok = await call(executor, "read_memory_file", path="../secrets.md")
    assert not ok
    result, ok = await call(executor, "read_memory_file", path="World/../../evil.md")
    assert not ok


async def test_list_memory_files(executor):
    result, ok = await call(executor, "list_memory_files")
    assert ok
    assert "World/" in result or "World" in result
    assert "campaign.md" in result


async def test_search_memory_files(executor, campaign):
    campaign.store.create("Places/mill.md", "# The Mill\n\nGrinds grain by the river.\n",
                          frontmatter={"id": "mill", "type": "place", "name": "Mill"})
    result, ok = await call(executor, "search_memory_files", query="grain")
    assert ok
    line = json.loads(result.splitlines()[0])
    assert line["path"] == "Places/mill.md"


# ------------------------------------------------------------------ create/update

async def test_create_memory_file_auto_id(executor, campaign):
    result, ok = await call(executor, "create_memory_file",
                            path="Characters/baker.md",
                            content="# The Baker\n\nFlour on her apron.\n",
                            frontmatter={"type": "character", "name": "The Baker"})
    assert ok
    fr = campaign.store.read("Characters/baker.md")
    assert fr.frontmatter["id"] == "baker"  # auto stable id from stem
    assert fr.frontmatter["created_at"] and fr.frontmatter["updated_at"]
    assert "Created Characters/baker.md" in result


async def test_create_duplicate_fails(executor, campaign):
    await call(executor, "create_memory_file", path="Notes.md", content="# Notes\n")
    result, ok = await call(executor, "create_memory_file", path="Notes.md", content="# again\n")
    assert not ok
    assert "already exists" in result


async def test_update_replace_preserves_frontmatter(executor, campaign):
    campaign.store.create("Characters/baker.md", "# Baker\n\n## Description\n\nOld.\n",
                          frontmatter={"id": "baker", "type": "character", "name": "Baker"})
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/baker.md",
                            content="# Baker\n\n## Description\n\nNew, warmer.\n")
    assert ok
    fr = campaign.store.read("Characters/baker.md")
    assert fr.frontmatter["id"] == "baker"
    assert "New, warmer." in fr.body


async def test_update_hash_conflict_reported(executor, campaign):
    campaign.store.create("Notes.md", "# Notes\n\nv1\n")
    h = campaign.store.read("Notes.md").hash
    campaign.store.write("Notes.md", "# Notes\n\nv2\n")  # simulate a concurrent edit
    result, ok = await call(executor, "update_memory_file", path="Notes.md",
                            content="# Notes\n\nv3\n", expected_hash=h)
    assert not ok
    assert "Conflict" in result


async def test_update_append_mode(executor, campaign):
    campaign.store.create("Journal/events.md", "# Events\n")
    result, ok = await call(executor, "update_memory_file", path="Journal/events.md",
                            content="The player promised to return.", mode="append")
    assert ok
    body = campaign.store.read("Journal/events.md").body
    assert "The player promised to return." in body
    assert "# Events" in body


# ------------------------------------------------------- append duplication guard

async def test_append_rejected_on_existing_heading(executor, campaign):
    campaign.store.create("Characters/pip.md",
                          "# Pip\n\n## Open questions\n\n- What is she saving for?\n")
    result, ok = await call(executor, "update_memory_file", path="Characters/pip.md",
                            content="## Open questions\n\n- What is she saving for? Updated.\n",
                            mode="append")
    assert not ok
    assert "replace_section" in result
    # the file is untouched
    assert campaign.store.read("Characters/pip.md").content.count("## Open questions") == 1


async def test_append_rejected_on_variant_heading(executor, campaign):
    campaign.store.create("Characters/pip.md",
                          "# Pip\n\n## Open questions about Pip (unconfirmed)\n\n"
                          "- What she is saving for (dodged the question).\n")
    result, ok = await call(executor, "update_memory_file", path="Characters/pip.md",
                            content="## Open questions about Pip (unconfirmed) — current\n",
                            mode="append")
    assert not ok
    assert "variant" in result


async def test_append_rejected_on_repeated_lines(executor, campaign):
    old = ("- The herbalist's delivery arrived and was accepted: chamomile counted in.\n"
           "- The unlisted oiled-cloth bundle is NOT stock — a private delivery.\n")
    campaign.store.create("Journal/threads.md", "# Threads\n\n" + old)
    result, ok = await call(executor, "update_memory_file", path="Journal/threads.md",
                            content=old + "- A genuinely new thread appeared at dusk.\n",
                            mode="append")
    assert not ok
    assert "already appear" in result


async def test_append_new_material_allowed(executor, campaign):
    campaign.store.create("Characters/baker.md",
                          "# Baker\n\n## First visit\n\nShe bought bread.\n")
    result, ok = await call(executor, "update_memory_file", path="Characters/baker.md",
                            content="## Second visit\n\nShe returned with a stranger in a grey cloak.\n",
                            mode="append")
    assert ok
    body = campaign.store.read("Characters/baker.md").body
    assert "First visit" in body and "Second visit" in body


async def test_append_minor_overlap_allowed(executor, campaign):
    campaign.store.create("Journal/threads.md",
                          "# Threads\n\n- The crystallized honey is deliberately left alone for now — no rush.\n")
    result, ok = await call(executor, "update_memory_file", path="Journal/threads.md",
                            content=("- The poplar bud tincture is remade and done: the new batch is strained and bottled.\n"
                                     "- The shop is open: doors unlocked, the morning trade under way.\n"),
                            mode="append")
    assert ok


async def test_update_replace_section(executor, campaign):
    campaign.store.create("Characters/baker.md",
                          "# Baker\n\n## Description\n\nOld.\n\n## Secrets\n\nKnows the roads.\n")
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/baker.md",
                            content="Mid-aged, missing two fingers.",
                            mode="replace_section", section_heading="## Description")
    assert ok
    body = campaign.store.read("Characters/baker.md").body
    assert "Mid-aged" in body and "Old." not in body
    assert "Knows the roads." in body


async def test_set_frontmatter_keeps_body(executor, campaign):
    campaign.store.create("Quests/q.md", "# Quest\n\nDetails.\n",
                          frontmatter={"id": "q1", "type": "quest", "status": "active"})
    result, ok = await call(executor, "set_frontmatter", path="Quests/q.md",
                            updates={"status": "completed"})
    assert ok
    fr = campaign.store.read("Quests/q.md")
    assert fr.frontmatter["status"] == "completed"
    assert "Details." in fr.body


# ------------------------------------------------------------------ move/archive/delete

async def test_move_rewrites_links(executor, campaign):
    campaign.store.create("Places/inn.md", "# Inn\n", frontmatter={"id": "inn", "type": "place"})
    campaign.store.create("World/notes.md", "At the [[Places/inn]].\n")
    result, ok = await call(executor, "move_memory_file",
                            from_path="Places/inn.md", to_path="Places/the-antler-inn.md")
    assert ok
    assert "[[Places/the-antler-inn.md]]" in campaign.store.read("World/notes.md").content


async def test_archive(executor, campaign):
    campaign.store.create("Temp.md", "# Temp\n")
    result, ok = await call(executor, "archive_memory_file", path="Temp.md")
    assert ok
    assert result.startswith("Archived to Archive/")
    assert not campaign.store.exists("Temp.md")


async def test_delete_requires_confirm(executor, campaign):
    campaign.store.create("Temp.md", "# Temp\n")
    result, ok = await call(executor, "delete_memory_file", path="Temp.md")
    assert not ok
    assert "confirm" in result
    assert campaign.store.exists("Temp.md")
    result, ok = await call(executor, "delete_memory_file", path="Temp.md", confirm=True)
    assert ok
    assert not campaign.store.exists("Temp.md")


async def test_delete_protects_campaign_file(executor, campaign):
    result, ok = await call(executor, "delete_memory_file", path="campaign.md", confirm=True)
    assert not ok
    assert campaign.store.exists("campaign.md")


# ------------------------------------------------------------------ skills

async def test_list_skills_shows_seeds(executor):
    result, ok = await call(executor, "list_skills")
    assert ok
    assert "slow-narrative-pacing" in result
    assert "character-continuity" in result


async def test_load_skill(executor):
    result, ok = await call(executor, "load_skill", path="Skills/slow-narrative-pacing.md")
    assert ok
    assert "SKILL:" in result
    assert "Slow Narrative Pacing" in result


async def test_load_skill_rejects_non_skill(executor, campaign):
    result, ok = await call(executor, "load_skill", path="World/premise.md")
    assert not ok
    assert "not a skill" in result


async def test_create_skill_and_duplicates(executor, campaign):
    result, ok = await call(executor, "create_skill", name="Mystery Management",
                            description="Keep mysteries ambiguous until earned.",
                            content="Reveal clues only through player action.",
                            tags=["mystery"])
    assert ok
    assert "Skills/mystery-management.md" in result
    result, ok = await call(executor, "create_skill", name="Mystery Management",
                            description="dup", content="dup")
    assert not ok
    assert "already exists" in result
    assert "update_skill" in result


async def test_update_skill_bumps_version(executor, campaign):
    result, ok = await call(executor, "update_skill",
                            path="Skills/slow-narrative-pacing.md",
                            content="Revised pacing instructions.",
                            description="Revised description.")
    assert ok
    fr = campaign.store.read("Skills/slow-narrative-pacing.md")
    assert fr.frontmatter["version"] == 2
    assert "Revised pacing instructions." in fr.body
    assert fr.frontmatter["description"] == "Revised description."
    assert campaign.store.versions("Skills/slow-narrative-pacing.md")


async def test_archive_skill(executor, campaign):
    result, ok = await call(executor, "archive_skill", path="Skills/character-continuity.md")
    assert ok
    assert not campaign.store.exists("Skills/character-continuity.md")


# ------------------------------------------------------------------ images

async def test_generate_image_unavailable_is_graceful(executor):
    result, ok = await call(executor, "generate_image", prompt="a misty inn")
    assert not ok
    assert "unavailable" in result.lower()
    assert "Continue the scene" in result  # guidance, not a crash


async def test_generate_image_saves_and_links(executor, campaign):
    fake = FakeImageProvider()
    ex = ToolExecutor(campaign, fake, turn_id=None)
    campaign.store.create("Places/inn.md", "# Inn\n",
                          frontmatter={"id": "inn", "type": "place", "name": "Inn"})
    result, ok = await call(ex, "generate_image", prompt="The Crooked Antler at dusk",
                            purpose="location", entity_path="Places/inn.md")
    assert ok
    assert "Illustration saved to images/" in result
    images = list((campaign.path / "images").glob("gen-*.png"))
    assert len(images) == 1
    assert images[0].read_bytes() == b"\x89PNG-fake-image-bytes"
    fr = campaign.store.read("Places/inn.md")
    assert fr.frontmatter["image"].startswith("images/gen-")
    rows = campaign.db.images_for_entity("Places/inn.md")
    assert len(rows) == 1
    assert rows[0]["purpose"] == "location"


async def test_generate_image_validates_purpose(campaign):
    fake = FakeImageProvider()
    ex = ToolExecutor(campaign, fake)
    result, ok = await call(ex, "generate_image", prompt="x", purpose="nonsense")
    assert not ok
    assert "purpose" in result
    assert fake.calls == []  # never reached the provider


# ------------------------------------------------------------------ auditing

async def test_mutations_are_attributed_and_logged(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/test.md",
               content="# Test\n", frontmatter={"type": "character", "name": "Test"})
    changes = campaign.db.changes()
    gm_creates = [c for c in changes if c["author"] == "gm" and c["op"] == "create"]
    assert gm_creates and gm_creates[0]["path"] == "Characters/test.md"


# ------------------------------------------------------------- calendar tool

async def test_advance_day_tool(executor, campaign):
    result, ok = await call(executor, "advance_day")
    assert ok
    assert "Day 2" in result
    assert campaign.store.read("campaign.md").frontmatter["day"] == 2
    result, ok = await call(executor, "advance_day", days=30)
    assert ok
    assert "Day 32" in result


async def test_advance_day_tool_validates_integer(executor, campaign):
    result, ok = await call(executor, "advance_day", days="abc")
    assert not ok
    assert "integer" in result
    assert campaign.store.read("campaign.md").frontmatter["day"] == 1


# --------------------------------------------------------- size-limit guard

async def test_gm_update_over_cap_refused_with_guidance(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md", content="# Pip\n")
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/pip.md", content="x" * 3000)
    assert not ok
    assert "limit" in result and "Sanitize" in result
    assert len(campaign.store.read("Characters/pip.md").content) < 3000  # unchanged


async def test_gm_append_over_cap_refused(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md", content="# Pip\n")
    result, ok = await call(executor, "update_memory_file", path="Characters/pip.md",
                            content="y" * 3000, mode="append")
    assert not ok and "limit" in result


async def test_gm_replace_section_over_cap_refused(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md",
               content="# Pip\n\n## Notes\n\nsmall\n")
    result, ok = await call(executor, "update_memory_file", path="Characters/pip.md",
                            content="x" * 3000, mode="replace_section",
                            section_heading="Notes")
    assert not ok and "limit" in result


async def test_gm_under_cap_and_shrinking_always_allowed(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md", content="# Pip\n")
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/pip.md", content="z" * 1500)
    assert ok  # 1500 + frontmatter stays under the 2000 cap
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/pip.md", content="tiny")
    assert ok  # shrinking always passes


async def test_gm_create_over_cap_refused(executor, campaign):
    result, ok = await call(executor, "create_memory_file",
                            path="Characters/huge.md", content="x" * 3000)
    assert not ok and "limit" in result
    assert not campaign.store.exists("Characters/huge.md")


async def test_gm_max_chars_override_raises_the_ceiling(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md", content="# Pip\n",
               frontmatter={"max_chars": 5000})
    result, ok = await call(executor, "update_memory_file",
                            path="Characters/pip.md", content="w" * 3000)
    assert ok


# ------------------------------------------------- pasted-separator artifacts

async def test_gm_replace_with_pasted_separator_does_not_double_frontmatter(executor, campaign):
    await call(executor, "create_memory_file", path="Characters/pip.md",
               content="# Pip\n\nfacts\n",
               frontmatter={"id": "pip", "type": "character", "name": "Pip"})
    fr = campaign.store.read("Characters/pip.md")
    # The model copies the read-response separator ('---' after HASH) along
    # with the file: content opens with a stray '---' before the real fm.
    pasted = "---\n" + fr.content + "\n\n- new beat\n"
    result, ok = await call(executor, "update_memory_file", path="Characters/pip.md",
                            content=pasted, mode="replace")
    assert ok
    text = campaign.store.read("Characters/pip.md").content
    assert text.count("---") == 2, f"frontmatter must stay single, got:\n{text[:200]}"
    assert text.count("id: pip") == 1
    assert "new beat" in text


async def test_gm_create_with_pasted_separator_strips_it(executor, campaign):
    result, ok = await call(executor, "create_memory_file", path="Characters/moth2.md",
                            content="---\n---\nid: moth2\ntype: character\n---\n\n# Moth2\n")
    assert ok
    fr = campaign.store.read("Characters/moth2.md")
    assert fr.frontmatter.get("id") == "moth2"
    assert fr.body.lstrip().startswith("# Moth2")


# ------------------------------------------------------------- story seeds

async def test_write_seeds_creates_staging_file(executor, campaign):
    result, ok = await call(executor, "write_seeds",
                            content="- A stranger may ask about the dark vial.")
    assert ok
    assert "Planted" in result
    fr = campaign.store.read("Journal/seeds.md")
    assert fr.frontmatter.get("type") == "staging"
    assert fr.frontmatter.get("id") == "seeds"
    assert "A stranger may ask about the dark vial." in fr.body


async def test_write_seeds_appends_additional_seeds(executor, campaign):
    await call(executor, "write_seeds", content="- First seed.")
    result, ok = await call(executor, "write_seeds", content="- Second seed.")
    assert ok
    body = campaign.store.read("Journal/seeds.md").body
    assert "First seed." in body and "Second seed." in body


async def test_write_seeds_replace_rewrites_file(executor, campaign):
    await call(executor, "write_seeds", content="- Old seed.")
    result, ok = await call(executor, "write_seeds",
                            content="- Fresh start.", mode="replace")
    assert ok
    body = campaign.store.read("Journal/seeds.md").body
    assert "Fresh start." in body
    assert "Old seed." not in body


async def test_write_seeds_rejects_empty_content(executor):
    result, ok = await call(executor, "write_seeds", content="")
    assert not ok
    assert "missing required argument" in result


async def test_write_seeds_rejects_bad_mode(executor):
    result, ok = await call(executor, "write_seeds", content="- x", mode="nope")
    assert not ok
    assert "mode" in result


async def test_write_seeds_is_attributed_to_gm(executor, campaign):
    await call(executor, "write_seeds", content="- A seed.")
    changes = campaign.db.changes()
    assert any(c["author"] == "gm" and c["path"] == "Journal/seeds.md" for c in changes)


async def test_write_seeds_remove_aborts_a_branch(executor, campaign):
    await call(executor, "write_seeds", content="- A stranger may ask about the vial.")
    await call(executor, "write_seeds", content="- Henrik returns tomorrow.")
    result, ok = await call(executor, "write_seeds",
                            content="stranger may ask about the vial", mode="remove")
    assert ok
    assert "Removed seed" in result
    body = campaign.store.read("Journal/seeds.md").body
    assert "stranger" not in body
    assert "Henrik returns tomorrow." in body


async def test_write_seeds_remove_no_match_lists_seeds(executor, campaign):
    await call(executor, "write_seeds", content="- The real seed.")
    result, ok = await call(executor, "write_seeds",
                            content="nonexistent thing", mode="remove")
    assert not ok
    assert "No seed matches" in result
    assert "The real seed." in result  # the listing helps the narrator retry


async def test_write_seeds_remove_on_missing_file_errors(executor):
    result, ok = await call(executor, "write_seeds", content="x", mode="remove")
    assert not ok
    assert "does not exist" in result