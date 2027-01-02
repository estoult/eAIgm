import pytest

from app.campaigns import CampaignService


def test_create_seeds_campaign_files(service, campaign):
    assert campaign.store.exists("campaign.md")
    assert campaign.store.exists("World/premise.md")
    assert campaign.store.exists("Characters/player.md")
    assert campaign.store.exists("Skills/slow-narrative-pacing.md")
    assert campaign.store.exists("Skills/character-continuity.md")
    premise = campaign.store.read("World/premise.md")
    assert "melancholic fantasy" in premise.body
    player = campaign.store.read("Characters/player.md")
    assert player.frontmatter["id"] == "player"
    assert player.frontmatter["name"] == "Aria"
    # the player sheet follows the character-section conventions
    for section in ("## Appearance", "## Personality", "## Relationships", "## Threads"):
        assert section in player.body
    skill = campaign.store.read("Skills/slow-narrative-pacing.md")
    assert skill.frontmatter["type"] == "skill"
    assert skill.frontmatter["enabled"] is True


def test_no_empty_directories_proliferation(campaign):
    # Only seeded content exists; Quests/Items/Journal appear on first use.
    dirs = {p.name for p in campaign.path.iterdir() if p.is_dir()}
    assert dirs == {"images", "World", "Characters", "Skills"}


def test_open_persists_state(service, campaign):
    campaign.db.add_message("player", "narrative", "hello")
    campaign.store.create("Places/inn.md", "# Inn\n", frontmatter={"id": "inn", "type": "place", "name": "Inn"})
    campaign.set_current_location("Places/inn.md")
    campaign.close()

    reopened = service.open(campaign.slug)
    assert reopened.name == "Test Campaign"
    assert [m["content"] for m in reopened.db.messages()] == ["hello"]
    assert reopened.current_location == "Places/inn.md"
    assert reopened.store.exists("Places/inn.md")
    reopened.close()


def test_get_state_reflects_files(campaign):
    campaign.store.create("Quests/missing-letter.md",
                          "# The Missing Letter\n\nFind the sealed letter.\n",
                          frontmatter={"id": "quest-letter", "type": "quest",
                                       "name": "The Missing Letter", "status": "active"})
    campaign.store.create("Items/sealed-letter.md",
                          "# Sealed Letter\n\nWax-sealed.\n",
                          frontmatter={"id": "item-letter", "type": "item",
                                       "name": "Sealed Letter", "quantity": 1, "owner": "player"})
    campaign.store.create("Places/inn.md", "# Inn\n\nA roadside inn.\n",
                          frontmatter={"id": "inn", "type": "place", "name": "The Crooked Antler",
                                       "image": "images/inn.png"})
    campaign.set_current_location("Places/inn.md")

    state = campaign.get_state()
    assert state["player"]["name"] == "Aria"
    assert state["current_location"]["name"] == "The Crooked Antler"
    assert state["current_location"]["image"] == "images/inn.png"
    assert state["quests"][0]["name"] == "The Missing Letter"
    assert state["quests"][0]["status"] == "active"
    assert state["inventory"][0]["name"] == "Sealed Letter"
    assert state["inventory"][0]["owner"] == "player"


def test_list_and_unique_slugs(service):
    a = service.create(name="Same Name", character_name="X")
    b = service.create(name="Same Name", character_name="X")
    assert a.slug != b.slug
    listings = {c["slug"] for c in service.list_campaigns()}
    assert {a.slug, b.slug} <= listings
    a.close(); b.close()


def test_delete_requires_confirm(service):
    c = service.create(name="Doomed", character_name="X")
    slug = c.slug
    c.close()
    with pytest.raises(ValueError):
        service.delete(slug)
    service.delete(slug, confirm=True)
    assert not (service.base / slug).exists()


def test_export_import_roundtrip(service, tmp_path):
    c = service.create(name="Exportable", character_name="Rim", premise="A quiet coast.")
    c.db.add_message("player", "narrative", "I step inside.")
    c.db.add_message("gm", "narrative", "The door creaks.")
    c.store.create("Characters/fisher.md", "# Fisher\n\nWeathered hands.\n",
                   frontmatter={"id": "fisher", "type": "character", "name": "Fisher"})
    (c.path / "images").mkdir(exist_ok=True)
    (c.path / "images" / "harbor.png").write_bytes(b"\x89PNG fake bytes")
    zip_path = service.export(c.slug, tmp_path / "campaign.zip")
    c.close()

    imported = service.import_zip(zip_path)
    assert imported.name == "Exportable"
    assert imported.slug != c.slug
    assert [m["content"] for m in imported.db.messages()] == ["I step inside.", "The door creaks."]
    assert imported.store.exists("Characters/fisher.md")
    assert (imported.path / "images" / "harbor.png").read_bytes() == b"\x89PNG fake bytes"
    imported.close()


def test_import_rejects_foreign_zip(service, tmp_path):
    import zipfile
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("random.txt", "not a campaign")
    with pytest.raises(ValueError):
        service.import_zip(bad)


# ------------------------------------------------------------------ calendar

def test_new_campaign_starts_at_day_1(campaign):
    assert campaign.day == 1
    fr = campaign.store.read("campaign.md")
    assert fr.frontmatter.get("day") == 1


def test_advance_day_updates_frontmatter(campaign):
    assert campaign.advance_day() == 2
    assert campaign.advance_day(30) == 32
    assert campaign.day == 32
    assert campaign.store.read("campaign.md").frontmatter["day"] == 32


def test_day_defaults_to_1_when_field_missing(campaign):
    from app import frontmatter as fm_mod
    content = campaign.store.read("campaign.md").content
    campaign.store.write("campaign.md", fm_mod.update_frontmatter(content, {}, ["day"]))
    assert campaign.day == 1


def test_get_state_includes_day_and_todos(campaign):
    state = campaign.get_state()
    assert state["day"] == 1
    assert state["todos"] == []
    campaign.store.create("Journal/todo.md",
                          "# To-do\n\n- [ ] Fix Pip's wrist\n- [x] Done thing\n",
                          frontmatter={"id": "todo", "type": "journal", "name": "To-do"})
    state = campaign.get_state()
    assert state["todos"] == ["Fix Pip's wrist"]


def test_seed_pacing_skill_allows_world_initiative():
    """The pacing skill must not brake story momentum: diagnosed from a live
    save where the GM never initiated anything — 'never introduce events to
    maintain momentum' left it with no mandate to move the world when the
    player was passive. Momentum is not drama; the world may initiate."""
    from app.campaigns import SEED_SKILLS
    body = next(s["body"] for s in SEED_SKILLS if s["id"] == "skill-slow-pacing")
    assert "the world may initiate" in body
    assert "merely to maintain momentum" not in body