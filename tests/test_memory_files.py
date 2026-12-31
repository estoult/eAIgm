import pytest

from app.memory_files import (FileConflictError, FileExistsError, MemoryError,
                              MemoryStore, PathSafetyError, SizeLimitError,
                              char_limit, content_hash)


# ---------------------------------------------------------------- basics

def test_create_merges_embedded_frontmatter_without_duplication(store):
    """GMs sometimes pass frontmatter twice (arg + embedded block); the file
    must end up with exactly one canonical block."""
    content = "---\nid: the-salt-lantern\ntype: place\nname: The Salt Lantern\n---\n\n# The Salt Lantern\n\nA tavern.\n"
    fr = store.create("Places/the-salt-lantern.md", content, author="gm",
                      frontmatter={"tags": ["tavern"]})
    text = fr.content
    assert text.count("\n---\n") == 1 or text.startswith("---\n")
    # exactly one frontmatter block
    assert text.count("---\n") == 2, text[:200]
    assert fr.frontmatter["id"] == "the-salt-lantern"
    assert fr.frontmatter["name"] == "The Salt Lantern"
    assert fr.frontmatter["tags"] == ["tavern"]
    assert fr.body.startswith("\n# The Salt Lantern")
    assert "A tavern." in fr.body
    # and the body carries no stray frontmatter markers
    assert not fr.body.lstrip().startswith("---")


def test_create_read_hash(store):
    fr = store.create("Characters/elena.md", "# Elena\n\nA young woman.\n",
                      frontmatter={"id": "character-elena", "type": "character", "name": "Elena"})
    assert fr.path == "Characters/elena.md"
    assert fr.frontmatter["id"] == "character-elena"
    assert fr.hash == content_hash(fr.content)
    again = store.read("Characters/elena.md")
    assert again.hash == fr.hash
    assert "A young woman." in again.body


def test_create_existing_raises(store):
    store.create("World/lore.md", "# Lore\n")
    with pytest.raises(FileExistsError):
        store.create("World/lore.md", "# Lore v2\n")


def test_write_conflict_detection(store):
    store.create("Notes.md", "first\n")
    fr = store.read("Notes.md")
    store.write("Notes.md", "second\n", author="player", expected_hash=fr.hash)
    old_hash = fr.hash  # now outdated
    with pytest.raises(FileConflictError):
        store.write("Notes.md", "third\n", author="player", expected_hash=old_hash)
    assert "third" not in store.read("Notes.md").content


def test_write_without_hash_always_applies(store):
    store.create("Notes.md", "first\n")
    store.write("Notes.md", "second\n")
    assert "second" in store.read("Notes.md").content


def test_versions_and_change_log(store, db):
    store.create("Places/inn.md", "# Inn\n", author="gm")
    fr = store.read("Places/inn.md")
    h = fr.hash
    store.write("Places/inn.md", "# Inn\n\nRenovated.\n", author="gm", expected_hash=h)
    versions = store.versions("Places/inn.md")
    assert len(versions) == 2  # create + update states recorded
    assert versions[0]["op"] == "update"
    changes = db.changes()
    assert {c["op"] for c in changes} >= {"create", "update"}


def test_restore_version(store):
    store.create("Places/inn.md", "# Inn v1\n")
    store.write("Places/inn.md", "# Inn v2\n")
    oldest = store.versions("Places/inn.md")[-1]
    restored = store.restore(oldest["id"], author="player")
    assert "Inn v1" in restored.content
    assert store.versions("Places/inn.md")[0]["op"] == "restore"


def test_append(store):
    store.create("Journal/events.md", "# Events\n")
    store.append("Journal/events.md", "Something happened.")
    body = store.read("Journal/events.md").body
    assert "Something happened." in body
    assert "# Events" in body


def test_replace_section_keeps_other_sections(store):
    store.create("Characters/elena.md",
                 "# Elena\n\n## Description\n\nTall.\n\n## Personality\n\nQuiet.\n\n## History\n\nBorn here.\n")
    store.replace_section("Characters/elena.md", "## Personality", "Warm but guarded.")
    body = store.read("Characters/elena.md").body
    assert "Warm but guarded." in body
    assert "Quiet." not in body
    assert "Tall." in body          # untouched section
    assert "Born here." in body     # section after the edited one survives


def test_replace_section_stops_at_same_level_heading(store):
    store.create("World/lore.md",
                 "# Lore\n\n## Age\n\nAncient.\n\n## Detail\n\n### Sub\n\nVery.\n\n## Next\n\nThing.\n")
    store.replace_section("World/lore.md", "## Age", "Youthful.")
    body = store.read("World/lore.md").body
    assert "Youthful." in body and "Ancient." not in body
    assert "### Sub" in body and "## Detail" in body and "## Next" in body


def test_replace_section_missing_raises(store):
    store.create("Notes.md", "# Notes\n\n## Real\n\nx\n")
    with pytest.raises(MemoryError) as exc:
        store.replace_section("Notes.md", "## Fake", "y")
    assert "Real" in str(exc.value)  # error lists existing sections


def test_replace_section_strips_matching_leading_heading(store):
    """The GM naturally pastes a section back including its heading; the tool
    keeps the heading, so a matching pasted heading must not double it
    (diagnosed from a live save: '## Orders' x2 in a character file)."""
    store.create("Characters/pip.md", "# Pip\n\n## Orders\n\n- old item\n",
                 frontmatter={"id": "pip", "type": "character"})
    fr = store.replace_section("Characters/pip.md", "## Orders",
                               "## Orders\n\n- new item\n")
    assert fr.content.count("## Orders") == 1
    assert "- new item" in fr.content
    assert "- old item" not in fr.content


def test_replace_section_keeps_nonmatching_leading_heading(store):
    store.create("Characters/pip.md", "# Pip\n\n## Orders\n\n- old\n",
                 frontmatter={"id": "pip"})
    fr = store.replace_section("Characters/pip.md", "## Orders",
                               "## Orders updated\n\n- new\n")
    assert "## Orders\n" in fr.content         # kept heading survives
    assert "## Orders updated" in fr.content   # a different heading is content


def test_set_frontmatter(store):
    store.create("Quests/q.md", "# Quest\n", frontmatter={"id": "q1", "type": "quest", "status": "active"})
    fr = store.set_frontmatter("Quests/q.md", updates={"status": "completed"})
    assert fr.frontmatter["status"] == "completed"
    assert fr.frontmatter["id"] == "q1"


# ------------------------------------------------------------ path safety

@pytest.mark.parametrize("bad", [
    "../escape.md",
    "World/../../escape.md",
    "/etc/passwd",
    "C:\\Windows\\evil.md",
    "C:/evil.md",
    "./../x.md",
    "",
    "   ",
])
def test_unsafe_paths_rejected(store, bad):
    with pytest.raises((PathSafetyError, MemoryError, ValueError)):
        store.resolve(bad)


def test_non_markdown_not_editable(store):
    with pytest.raises(PathSafetyError):
        store.resolve("campaign.db")


def test_valid_paths_accepted(store):
    assert store.resolve("Characters/elena.md").name == "elena.md"
    assert store.resolve("World/premise.md").name == "premise.md"


# ------------------------------------------------------- move / archive / delete

def test_move_updates_links_and_versions(store):
    store.create("Places/inn.md", "# Inn\n\nRustic.\n",
                 frontmatter={"id": "inn", "type": "place", "name": "Inn"})
    store.create("Places/tavern.md", "# Tavern\n\nSee [[Places/inn]] and the [[inn]].\n",
                 frontmatter={"id": "tavern", "type": "place", "name": "Tavern"})
    store.create("World/notes.md", "The [[Places/tavern]] was lively. The [[inn]] remains.\n")

    moved = store.move("Places/tavern.md", "Places/gilded-tavern.md", author="gm")
    assert moved.path == "Places/gilded-tavern.md"
    assert not store.exists("Places/tavern.md")

    notes = store.read("World/notes.md").content
    assert "[[Places/gilded-tavern.md]]" in notes  # path link rewritten
    assert "[[inn]]" in notes                      # id link untouched
    tavern_body = store.read("Places/gilded-tavern.md").body
    assert "[[Places/inn]]" in tavern_body         # refs to other places preserved
    assert "[[inn]]" in tavern_body

    assert store.versions("Places/gilded-tavern.md"), "versions should follow the move"
    assert not store.versions("Places/tavern.md")


def test_move_onto_existing_raises(store):
    store.create("A.md", "a\n")
    store.create("B.md", "b\n")
    with pytest.raises(FileExistsError):
        store.move("A.md", "B.md")


def test_archive_moves_to_archive(store):
    store.create("Characters/old-guy.md", "# Old Guy\n", frontmatter={"id": "old-guy"})
    archived = store.archive("Characters/old-guy.md", author="gm")
    assert archived.path.startswith("Archive/")
    assert not store.exists("Characters/old-guy.md")


def test_delete_requires_confirm_and_protects_campaign(store):
    store.create("Temp.md", "x\n")
    with pytest.raises(MemoryError):
        store.delete("Temp.md")
    store.delete("Temp.md", confirm=True)
    assert not store.exists("Temp.md")
    with pytest.raises(MemoryError):
        store.delete("campaign.md", confirm=True)


# ---------------------------------------------------------------- search

def test_search_finds_title_body_tags(store):
    store.create("Places/inn.md", "# The Crooked Antler\n\nA roadside inn.\n",
                 frontmatter={"id": "inn", "type": "place", "name": "Crooked Antler", "tags": ["settlement"]})
    store.create("Characters/miller.md", "# The Miller\n\nGrinds grain.\n",
                 frontmatter={"id": "miller", "type": "character", "name": "Miller"})
    results = store.search("crooked antler")
    assert results and results[0]["path"] == "Places/inn.md"
    results = store.search("grain")
    assert results and results[0]["path"] == "Characters/miller.md"
    results = store.search("settlement")
    assert results and results[0]["path"] == "Places/inn.md"


def test_search_excludes_archived_by_default(store):
    store.create("Places/gone.md", "# Gone\n\nabandoned place\n", frontmatter={"id": "gone"})
    store.archive("Places/gone.md")
    assert store.search("abandoned") == []
    assert store.search("abandoned", include_archived=True)


def test_search_no_results(store):
    store.create("Notes.md", "plain\n")
    assert store.search("zzz qwx vrq") == []


# ------------------------------------------------------------- listing/links

def test_list_and_tree(store):
    store.create("World/lore.md", "# Lore\n")
    entries = store.list_files("World")
    assert entries[0]["path"] == "World/lore.md"
    tree = store.tree()
    names = {n["name"] for n in tree}
    assert "World" in names
    assert "campaign.md" in names


def test_resolve_link_by_id_path_stem(store):
    store.create("Places/inn.md", "# Inn\n", frontmatter={"id": "inn"})
    assert store.resolve_link("inn") == "Places/inn.md"
    assert store.resolve_link("Places/inn.md") == "Places/inn.md"
    assert store.resolve_link("Places/inn") == "Places/inn.md"
    assert store.resolve_link("nonexistent-thing") is None


def test_atomic_write_leaves_no_temp_files(store):
    store.create("Notes.md", "x\n")
    store.write("Notes.md", "y\n")
    leftovers = [p for p in store.root.rglob("*.tmp-*")]
    assert not leftovers


# ------------------------------------------------------------- size limits

def test_char_limit_dir_rules():
    assert char_limit("Characters/pip.md") == 2000
    assert char_limit("Places/inn.md") == 2000
    assert char_limit("Items/sword.md") == 1500
    assert char_limit("Quests/q.md") == 2000
    assert char_limit("World/lore.md") == 4000
    assert char_limit("Journal/threads.md") == 4000
    assert char_limit("Skills/x.md") == 3000
    assert char_limit("Memories/sessions/session-001.md") == 6000
    assert char_limit("campaign.md") == 3000           # root default
    assert char_limit("Notes/misc.md") == 3000         # default fallback


def test_char_limit_archive_uncapped():
    assert char_limit("Archive/pip.md") is None


def test_char_limit_frontmatter_override():
    assert char_limit("Characters/pip.md", {"max_chars": 5000}) == 5000
    assert char_limit("Characters/pip.md", {"max_chars": "abc"}) == 2000      # invalid → dir rule
    assert char_limit("Characters/pip.md", {"max_chars": 10}) == 200          # clamped low
    assert char_limit("Characters/pip.md", {"max_chars": 10 ** 9}) == 200000  # clamped high


def test_store_write_enforces_max_chars(store):
    store.create("Characters/big.md", "# Big\n")
    with pytest.raises(SizeLimitError):
        store.write("Characters/big.md", "x" * 500, max_chars=100)
    fr = store.write("Characters/big.md", "y" * 50, max_chars=100)  # under → OK
    assert len(fr.content) == 50
    fr = store.write("Characters/big.md", "z" * 500)  # UI path: no cap → always OK
    assert len(fr.content) == 500


def test_store_create_enforces_max_chars(store):
    with pytest.raises(SizeLimitError):
        store.create("Places/huge.md", "x" * 500, max_chars=100)
    assert not store.exists("Places/huge.md")  # nothing was written
    store.create("Places/small.md", "x" * 50, max_chars=100)


def test_store_append_and_replace_section_enforce(store):
    store.create("Journal/log.md", "a" * 50)
    with pytest.raises(SizeLimitError):
        store.append("Journal/log.md", "b" * 500, max_chars=100)
    fr = store.append("Journal/log.md", "b" * 10, max_chars=100)
    assert len(fr.content) <= 100

    store.create("Characters/sec.md", "# Sec\n\n## Part\n\nold body\n\n## Keep\n\nstuff\n")
    with pytest.raises(SizeLimitError):
        store.replace_section("Characters/sec.md", "Part", "x" * 500, max_chars=60)
    fr = store.replace_section("Characters/sec.md", "Part", "tiny", max_chars=60)
    assert len(fr.content) <= 60


def test_tree_and_size_info_expose_caps(store):
    store.create("Characters/pip.md", "# Pip\n\n" + "x" * 100,
                 frontmatter={"id": "pip", "type": "character", "name": "Pip"})
    info = store.size_info("Characters/pip.md")
    assert info["max_chars"] == 2000
    assert info["override"] is False
    assert info["pct"] == round(info["chars"] * 100 / 2000)

    store.set_frontmatter("Characters/pip.md", updates={"max_chars": 5000})
    info = store.size_info("Characters/pip.md")
    assert info["max_chars"] == 5000
    assert info["override"] is True

    tree = store.tree()
    chars_node = next(n for n in tree if n["path"] == "Characters/")
    pip_node = next(c for c in chars_node["children"] if c["name"] == "pip.md")
    assert pip_node["max_chars"] == 5000
    assert pip_node["chars"] > 0
    assert pip_node["pct"] >= 0
