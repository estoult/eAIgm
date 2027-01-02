"""Standard section conventions for campaign memory files.

Memory files are the campaign's source of truth; a consistent structure keeps
them navigable for both the GM and the player. The archivist organizes entity
files into these sections (reorganizing existing prose during sanitize passes),
and campaign creation seeds the player character sheet from the character
template.

Sections are keyed by a file's top-level directory (robust against inconsistent
`type` frontmatter). Empty standard sections are fine — they mark the expected
structure — but content is never invented to fill them.
"""

# top-level directory -> ordered (section heading, what belongs there)
ENTITY_SECTIONS: dict[str, list[tuple[str, str]]] = {
    "Characters": [
        ("Appearance", "physical description, distinguishing features, bearing"),
        ("Personality", "temperament, motivations, voice, quirks, how they act under stress"),
        ("Relationships", "one short line per connection: [[other]] — how you are bound"),
        ("Threads", "plot threads involving this character — current state, not a replay log"),
    ],
    "Places": [
        ("Description", "look, feel, layout, atmosphere, sounds and smells"),
        ("Points of Interest", "notable spots, rooms, stalls or features within or near"),
        ("Inhabitants", "who lives or works here — [[links]] with a short note each"),
        ("Secrets", "hidden or not-yet-revealed things the story has established (never invent)"),
    ],
    "Items": [
        ("Description", "what it is, appearance, condition"),
        ("Properties", "functional or magical properties, uses, quirks, dangers"),
        ("Ownership", "who holds it now, quantity, where it is"),
        ("Status", "active / resolved / consumed / transferred / lost — keep it truthful"),
    ],
}


def sections_for(path: str) -> list[tuple[str, str]]:
    """The standard sections for a file path, by its top-level directory."""
    top = (path or "").lstrip("/").split("/", 1)[0]
    return ENTITY_SECTIONS.get(top, [])


def sections_oneline() -> str:
    """Compact summary for tool descriptions: 'Characters/: A, B; Places/: ...'."""
    return "; ".join(f"{d}/: " + ", ".join(h for h, _ in s)
                     for d, s in ENTITY_SECTIONS.items())


def conventions_rule() -> str:
    """Full instruction block appended to the archivist's system prompt."""
    lines = ["# File conventions — standard sections", "",
             "Keep entity files in consistent sections so the notebook stays "
             "navigable:"]
    for d, sections in ENTITY_SECTIONS.items():
        lines.append(f"- {d}/: " + ", ".join(f"## {h}" for h, _ in sections))
    lines += [
        "",
        "Write new entity content into these sections, and when sanitizing, "
        "reorganize free prose into them. Keep Relationships to one short line "
        "per connection — \"[[other]] — how you are bound\" — so the social web "
        "stays navigable and the right skill is easy to find. Never invent "
        "content to fill a section; leaving a standard section empty is fine "
        "(it marks the expected structure).",
    ]
    return "\n".join(lines)


def render_template(path: str, title: str,
                    fills: dict[str, str] | None = None) -> str:
    """A section skeleton for a new entity file.

    `fills` maps a section heading to initial content (e.g. the player
    description under Appearance). Sections without a fill render as a bare
    heading — they mark the expected structure.
    """
    fills = fills or {}
    parts = [f"# {title.strip()}"]
    for heading, _hint in sections_for(path):
        body = str(fills.get(heading, "")).strip()
        parts.append(f"## {heading}\n\n{body}" if body else f"## {heading}")
    return "\n\n".join(parts) + "\n"