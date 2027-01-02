"""Unit tests for the file-section conventions (app/conventions.py) and their
wiring into the archivist prompt, the create_memory_file tool, and campaign
creation."""

from app import conventions
from app.archivist import ARCHIVIST_SYSTEM
from app.tools import TOOLS


def test_entity_sections_cover_the_three_entity_types():
    assert set(conventions.ENTITY_SECTIONS) == {"Characters", "Places", "Items"}


def test_character_sections_match_the_agreed_convention():
    headings = [h for h, _ in conventions.sections_for("Characters/x.md")]
    assert headings == ["Appearance", "Personality", "Relationships", "Threads"]


def test_sections_for_returns_empty_for_non_entity_directories():
    assert conventions.sections_for("World/premise.md") == []
    assert conventions.sections_for("Journal/threads.md") == []
    assert conventions.sections_for("Skills/x.md") == []
    assert conventions.sections_for("") == []


def test_render_template_seeds_headings_and_fills():
    body = conventions.render_template(
        "Characters/elena.md", "Elena", fills={"Appearance": "Silver-haired."})
    assert body.startswith("# Elena")
    for heading in ("## Appearance", "## Personality", "## Relationships", "## Threads"):
        assert heading in body
    assert "Silver-haired." in body
    # the fill sits under its heading, before the next section
    assert body.index("Silver-haired.") < body.index("## Personality")


def test_render_template_without_sections_is_just_a_title():
    assert conventions.render_template("World/lore.md", "Lore") == "# Lore\n"


def test_conventions_rule_lists_every_section_and_the_guardrails():
    rule = conventions.conventions_rule()
    for directory, sections in conventions.ENTITY_SECTIONS.items():
        assert directory in rule
        for heading, _ in sections:
            assert f"## {heading}" in rule
    assert "Never invent" in rule    # no fabricated filler content
    assert "Relationships" in rule   # the social-web / skill-finding guidance


def test_sections_oneline_summary():
    line = conventions.sections_oneline()
    assert "Characters/: Appearance" in line
    assert "Items/: Description" in line


def test_archivist_system_prompt_carries_the_conventions():
    # the archivist is the only canon writer, so its prompt must teach sections
    assert "File conventions" in ARCHIVIST_SYSTEM
    assert "## Appearance" in ARCHIVIST_SYSTEM
    assert "## Points of Interest" in ARCHIVIST_SYSTEM
    assert "## Ownership" in ARCHIVIST_SYSTEM


def test_create_memory_file_tool_description_mentions_the_sections():
    desc = next(t["function"]["description"] for t in TOOLS
                if t["function"]["name"] == "create_memory_file")
    assert "Appearance" in desc and "Relationships" in desc and "Ownership" in desc