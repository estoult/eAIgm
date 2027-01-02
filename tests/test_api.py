"""API-level tests: routes, locks, validation, SSE turn streaming, export/import."""
from __future__ import annotations

import io
import json
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.campaigns import CampaignService
from app.main import app
from app.providers.images import NullImageProvider
from fakes import ScriptedProvider
from app.providers.base import ChatResult

TEST_KEY = "***" + "api-value-7788"


@pytest.fixture
def client(data_dir):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def slug(client):
    r = client.post("/api/campaigns", json={
        "name": "API Campaign", "character_name": "Tester",
        "character_description": "A curious tester.", "premise": "A test premise about moths."})
    assert r.status_code == 200, r.text
    return r.json()["slug"]


def set_turn_state(slug, state):
    campaign = CampaignService().open(slug)
    campaign.db.set_turn_state(state)
    campaign.close()


# ---------------------------------------------------------------------- meta

def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_settings_masked_roundtrip(client):
    values = {"base_url": "https://example.test/v1", "model": "m1"}
    values["api" + "_key"] = TEST_KEY
    r = client.put("/api/settings", json={"section": "llm", "values": values})
    assert r.status_code == 200
    view = r.json()
    assert view["llm"]["api_key"] == ""
    assert view["llm"]["api_key_set"] is True
    assert TEST_KEY not in json.dumps(view)
    assert TEST_KEY not in client.get("/api/settings").text


def test_settings_reasoning_effort_roundtrip(client):
    r = client.put("/api/settings",
                   json={"section": "llm", "values": {"reasoning_effort": "high"}})
    assert r.status_code == 200
    assert r.json()["llm"]["reasoning_effort"] == "high"
    assert client.get("/api/settings").json()["llm"]["reasoning_effort"] == "high"


def test_settings_rejects_bad_section(client):
    r = client.put("/api/settings", json={"section": "nope", "values": {}})
    assert r.status_code == 400


def test_connection_test_requires_config(client):
    r = client.post("/api/settings/test")
    assert r.status_code == 400


# ----------------------------------------------------------------- campaigns

def test_create_campaign_requires_name(client):
    r = client.post("/api/campaigns", json={"character_name": "X"})
    assert r.status_code == 400


def test_campaign_lifecycle(client, slug):
    listed = client.get("/api/campaigns").json()
    assert any(c["slug"] == slug for c in listed)

    state = client.get(f"/api/campaigns/{slug}/state").json()
    assert state["player"]["name"] == "Tester"
    assert state["turn_state"] == "idle"

    assert client.get(f"/api/campaigns/{slug}/messages").json()["messages"] == []

    assert client.delete(f"/api/campaigns/{slug}").status_code == 400  # no confirm
    assert client.delete(f"/api/campaigns/{slug}", params={"confirm": "true"}).status_code == 200
    assert client.get(f"/api/campaigns/{slug}/state").status_code == 404


# --------------------------------------------------------------- memory files

def test_file_read_update_conflict(client, slug):
    r = client.get(f"/api/campaigns/{slug}/file", params={"path": "World/premise.md"})
    assert r.status_code == 200
    data = r.json()
    assert "test premise" in data["file"]["content"]
    h = data["file"]["hash"]

    new_content = data["file"]["content"] + "\nMoths gather here.\n"
    r2 = client.put(f"/api/campaigns/{slug}/file",
                    json={"path": "World/premise.md", "content": new_content,
                          "expected_" + "hash": h})
    assert r2.status_code == 200

    # stale hash -> 409
    r3 = client.put(f"/api/campaigns/{slug}/file",
                    json={"path": "World/premise.md", "content": "x\n",
                          "expected_" + "hash": h})
    assert r3.status_code == 409


def test_file_create_duplicate_conflict(client, slug):
    r = client.post(f"/api/campaigns/{slug}/file",
                    json={"path": "World/premise.md", "content": "dup\n"})
    assert r.status_code == 409
    r = client.post(f"/api/campaigns/{slug}/file",
                    json={"path": "Notes/new.md", "content": "# Fresh\n"})
    assert r.status_code == 200


def test_player_edits_locked_during_turn(client, slug):
    set_turn_state(slug, "generating")
    try:
        r = client.put(f"/api/campaigns/{slug}/file",
                       json={"path": "World/premise.md", "content": "nope\n"})
        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "turn_active"
        # reads still work
        assert client.get(f"/api/campaigns/{slug}/file",
                          params={"path": "World/premise.md"}).status_code == 200
    finally:
        set_turn_state(slug, "idle")


def test_path_traversal_rejected_by_api(client, slug):
    r = client.get(f"/api/campaigns/{slug}/file", params={"path": "../secrets.md"})
    assert r.status_code == 400
    r = client.put(f"/api/campaigns/{slug}/file",
                   json={"path": "World/../../evil.md", "content": "x\n"})
    assert r.status_code == 400


def test_search_endpoint(client, slug):
    r = client.get(f"/api/campaigns/{slug}/search", params={"q": "moths"})
    assert r.status_code == 200
    results = r.json()["results"]
    assert results and results[0]["path"] == "World/premise.md"


def test_history_and_restore(client, slug):
    data = client.get(f"/api/campaigns/{slug}/file", params={"path": "campaign.md"}).json()
    original = data["file"]["content"]
    client.put(f"/api/campaigns/{slug}/file",
               json={"path": "campaign.md", "content": original + "\nEdited once.\n",
                     "expected_" + "hash": data["file"]["hash"]})
    client.put(f"/api/campaigns/{slug}/file",
               json={"path": "campaign.md", "content": original + "\nEdited twice.\n"})
    versions = client.get(f"/api/campaigns/{slug}/file", params={"path": "campaign.md"}).json()["versions"]
    assert len(versions) >= 2
    oldest_id = versions[-1]["id"]
    r = client.post(f"/api/campaigns/{slug}/file/restore", json={"version_id": oldest_id})
    assert r.status_code == 200
    restored = client.get(f"/api/campaigns/{slug}/file", params={"path": "campaign.md"}).json()
    assert "Edited twice" not in restored["file"]["content"]


def test_move_archive_delete_endpoints(client, slug):
    client.post(f"/api/campaigns/{slug}/file",
                json={"path": "Temp/notes.md", "content": "# Temp\n"})
    r = client.post(f"/api/campaigns/{slug}/file/move",
                    json={"from_path": "Temp/notes.md", "to_path": "Temp/moved.md"})
    assert r.status_code == 200
    r = client.post(f"/api/campaigns/{slug}/file/archive", json={"path": "Temp/moved.md"})
    assert r.status_code == 200
    assert r.json()["file"]["path"].startswith("Archive/")
    r = client.delete(f"/api/campaigns/{slug}/file", params={"path": "Archive/moved.md"})
    assert r.status_code == 400  # needs confirm
    r = client.delete(f"/api/campaigns/{slug}/file",
                      params={"path": "Archive/moved.md", "confirm": "true"})
    assert r.status_code == 200


def test_image_endpoint_confined(client, slug):
    r = client.get(f"/api/campaigns/{slug}/image", params={"path": "../campaign.db"})
    assert r.status_code == 400
    r = client.get(f"/api/campaigns/{slug}/image", params={"path": "images/nope.png"})
    assert r.status_code == 404


# ---------------------------------------------------------------------- turns

def test_turn_without_provider_is_rejected(client, slug):
    r = client.post(f"/api/campaigns/{slug}/turns", json={"text": "hello"})
    assert r.status_code == 400
    assert "Settings" in r.json()["detail"]


def test_turn_busy_conflict(client, slug, monkeypatch):
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: ScriptedProvider([]))
    set_turn_state(slug, "generating")
    try:
        r = client.post(f"/api/campaigns/{slug}/turns", json={"text": "hello"})
        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "turn_active"
    finally:
        set_turn_state(slug, "idle")


def test_turn_streams_and_persists(client, slug, monkeypatch):
    provider = ScriptedProvider([ChatResult(content="First beat.\n\n---\n\nSecond beat.")])
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: provider)
    monkeypatch.setattr("app.main.make_image_provider", lambda cfg: NullImageProvider())

    with client.stream("POST", f"/api/campaigns/{slug}/turns",
                       json={"text": "I light a lantern and look around."}) as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        body = r.read().decode()

    assert "event: delta" in body
    assert "event: message" in body
    assert "event: done" in body
    done = json.loads([l for l in body.splitlines() if l.startswith("data:")][-1][6:])
    assert done["status"] == "complete"

    msgs = client.get(f"/api/campaigns/{slug}/messages").json()["messages"]
    roles = [m["role"] for m in msgs]
    assert roles == ["player", "gm", "gm"]
    assert msgs[-1]["content"] == "Second beat."

    # the turn is over: state idle, edits unlocked again
    assert client.get(f"/api/campaigns/{slug}/turn-state").json()["state"] == "idle"
    r = client.post(f"/api/campaigns/{slug}/file",
                    json={"path": "Notes/after.md", "content": "# ok\n"})
    assert r.status_code == 200  # would be 409 if the turn lock were still held


def test_archivist_records_automatically_after_turn(client, slug, monkeypatch):
    """The narrator is read-only: the automatic archivist pass after the turn is
    what writes the story into the notebook. Scripted flow: the narrator
    narrates, then the archivist records a character, then reports done."""
    from app.providers.base import ToolCall
    tc = ToolCall(id="d1", name="create_memory_file", arguments=json.dumps({
        "path": "Characters/lamplighter.md",
        "content": "# The Lamplighter\n\nShe lights the lamps at dusk.\n",
        "frontmatter": {"type": "character", "name": "The Lamplighter"}}))
    provider = ScriptedProvider([
        ChatResult(content="You spot a lamplighter on the corner."),  # narrator
        ChatResult(content="", tool_calls=[tc]),                     # archivist records
        ChatResult(content="Recorded the lamplighter."),             # archivist report
    ])
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: provider)
    monkeypatch.setattr("app.main.make_image_provider", lambda cfg: NullImageProvider())

    with client.stream("POST", f"/api/campaigns/{slug}/turns",
                       json={"text": "I look toward the corner."}) as r:
        body = r.read().decode()

    assert "event: done" in body
    # the archivist phase ran after the turn (its per-iteration events are in-stream)
    assert "archivist_status" in body
    # the automatic archivist recorded the character the narrator described
    r = client.get(f"/api/campaigns/{slug}/file",
                   params={"path": "Characters/lamplighter.md"})
    assert r.status_code == 200


def test_turn_tool_call_visible_in_events(client, slug, monkeypatch):
    from app.providers.base import ToolCall
    tc = ToolCall(id="c1", name="create_memory_file", arguments=json.dumps({
        "path": "Characters/moth-keeper.md",
        "content": "# The Moth Keeper\n\nShe counts the lamps every night.\n",
        "frontmatter": {"type": "character", "name": "The Moth Keeper"}}))
    provider = ScriptedProvider([
        ChatResult(content="", tool_calls=[tc]),
        ChatResult(content="The Moth Keeper bows."),
    ])
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: provider)
    monkeypatch.setattr("app.main.make_image_provider", lambda cfg: NullImageProvider())

    with client.stream("POST", f"/api/campaigns/{slug}/turns",
                       json={"text": "I ask about the lamps."}) as r:
        body = r.read().decode()
    assert "event: tool" in body
    assert "create_memory_file" in body

    state = client.get(f"/api/campaigns/{slug}/state").json()
    assert client.get(f"/api/campaigns/{slug}/file",
                      params={"path": "Characters/moth-keeper.md"}).status_code == 200
    changes = client.get(f"/api/campaigns/{slug}/changes").json()["changes"]
    assert any(ch["author"] == "gm" and ch["op"] == "create" for ch in changes)


def test_cancel_without_active_turn(client, slug):
    r = client.post(f"/api/campaigns/{slug}/cancel")
    assert r.json()["ok"] is False


def test_retry_reruns_dangling_player_message(client, slug, monkeypatch):
    # simulate the trailing state: a player message whose turn was interrupted
    campaign = CampaignService().open(slug)
    mid = campaign.db.add_message("player", "narrative", "I ring the bell again.")
    tid = campaign.db.create_turn(model="test-gm", player_message_id=mid)
    campaign.db.finish_turn(tid, "interrupted",
                            error="Turn interrupted (application restart)")
    campaign.db.set_turn_state("idle")
    campaign.close()

    provider = ScriptedProvider([ChatResult(content="The bell answers you."),
                                 ChatResult(content="NONE")])  # 2nd = memory pass
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: provider)
    monkeypatch.setattr("app.main.make_image_provider", lambda cfg: NullImageProvider())

    with client.stream("POST", f"/api/campaigns/{slug}/turns/retry", json={}) as r:
        assert r.status_code == 200
        body = r.read().decode()
    assert "event: done" in body

    msgs = client.get(f"/api/campaigns/{slug}/messages").json()["messages"]
    assert [m["role"] for m in msgs] == ["player", "gm"]  # not duplicated
    assert msgs[-1]["content"] == "The bell answers you."

    campaign = CampaignService().open(slug)
    turns = campaign.db.conn.execute("SELECT * FROM turns ORDER BY id").fetchall()
    assert [t["status"] for t in turns] == ["interrupted", "complete"]
    assert turns[1]["player_message_id"] == mid
    campaign.close()


def test_retry_without_messages_is_404(client, slug):
    r = client.post(f"/api/campaigns/{slug}/turns/retry", json={})
    assert r.status_code == 404


def test_retry_rejected_while_busy(client, slug):
    set_turn_state(slug, "generating")
    try:
        r = client.post(f"/api/campaigns/{slug}/turns/retry", json={})
        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "turn_active"
    finally:
        set_turn_state(slug, "idle")


# ---------------------------------------------------------------- archivist pass

def test_archivist_streams_report(client, slug, monkeypatch):
    provider = ScriptedProvider([ChatResult(content="All coherent. No changes.")])
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: provider)
    monkeypatch.setattr("app.main.make_image_provider", lambda cfg: NullImageProvider())

    with client.stream("POST", f"/api/campaigns/{slug}/archivist", json={}) as r:
        assert r.status_code == 200
        body = r.read().decode()
    assert "event: done" in body
    done = json.loads([l for l in body.splitlines() if l.startswith("data:")][-1][6:])
    assert done["status"] == "complete"
    assert done["report"] == "All coherent. No changes."
    assert client.get(f"/api/campaigns/{slug}/turn-state").json()["state"] == "idle"
    # the archivist never touches the transcript
    assert client.get(f"/api/campaigns/{slug}/messages").json()["messages"] == []


def test_archivist_without_provider_is_rejected(client, slug):
    r = client.post(f"/api/campaigns/{slug}/archivist", json={})
    assert r.status_code == 400
    assert "Settings" in r.json()["detail"]


def test_archivist_busy_conflict(client, slug, monkeypatch):
    monkeypatch.setattr("app.main.make_chat_provider", lambda cfg: ScriptedProvider([]))
    set_turn_state(slug, "generating")
    try:
        r = client.post(f"/api/campaigns/{slug}/archivist", json={})
        assert r.status_code == 409
        assert r.json()["detail"]["error"] == "turn_active"
    finally:
        set_turn_state(slug, "idle")


# ------------------------------------------------------------ export/import

def test_export_import_roundtrip(client, slug):
    client.post(f"/api/campaigns/{slug}/file",
                json={"path": "Characters/fisher.md", "content": "# Fisher\n",
                      "frontmatter": {"type": "character", "name": "Fisher"}})
    r = client.get(f"/api/campaigns/{slug}/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    data = io.BytesIO(r.content)
    assert zipfile.is_zipfile(data)

    data.seek(0)
    r = client.post("/api/campaigns/import",
                    files={"file": ("imported.zip", data.getvalue(), "application/zip")})
    assert r.status_code == 200, r.text
    new_slug = r.json()["slug"]
    assert new_slug != slug
    fr = client.get(f"/api/campaigns/{new_slug}/file", params={"path": "Characters/fisher.md"})
    assert fr.status_code == 200
    assert fr.json()["file"]["frontmatter"]["name"] == "Fisher"


def test_import_rejects_garbage(client):
    r = client.post("/api/campaigns/import",
                    files={"file": ("bad.zip", b"not a zip at all", "application/zip")})
    assert r.status_code == 400


# ---------------------------------------------------------- file size caps

def test_file_get_includes_size_info(client, slug):
    data = client.get(f"/api/campaigns/{slug}/file", params={"path": "World/premise.md"}).json()
    size = data["size_info"]
    assert size["max_chars"] == 4000          # World rule
    assert size["chars"] == len(data["file"]["content"])
    assert size["override"] is False
    assert size["pct"] >= 0


def test_tree_nodes_carry_size_info(client, slug):
    client.post(f"/api/campaigns/{slug}/file",
                json={"path": "Characters/moth.md", "content": "# Moth\n" + "x" * 2400,
                      "frontmatter": {"type": "character", "name": "Moth"}})
    tree = client.get(f"/api/campaigns/{slug}/files/tree").json()["tree"]
    chars_node = next(n for n in tree if n["path"] == "Characters/")
    moth = next(c for c in chars_node["children"] if c["name"] == "moth.md")
    assert moth["max_chars"] == 2000
    assert moth["pct"] >= 100   # over the cap (the UI path allows the write)


def test_set_max_chars_endpoint(client, slug):
    client.post(f"/api/campaigns/{slug}/file",
                json={"path": "Characters/moth.md", "content": "# Moth\n",
                      "frontmatter": {"type": "character", "name": "Moth"}})
    r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                    json={"path": "Characters/moth.md", "max_chars": 5000})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["max_chars"] == 5000 and body["override"] is True
    fm = client.get(f"/api/campaigns/{slug}/file",
                    params={"path": "Characters/moth.md"}).json()["file"]["frontmatter"]
    assert fm["max_chars"] == 5000

    r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                    json={"path": "Characters/moth.md", "max_chars": None})
    assert r.status_code == 200
    assert r.json()["override"] is False
    assert r.json()["max_chars"] == 2000  # back to the Characters rule


def test_set_max_chars_validates(client, slug):
    r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                    json={"path": "World/premise.md", "max_chars": 10})
    assert r.status_code == 400
    r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                    json={"path": "World/premise.md", "max_chars": "abc"})
    assert r.status_code == 400
    r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                    json={"path": "Notes/nope.md", "max_chars": 5000})
    assert r.status_code == 404


def test_set_max_chars_locked_during_turn(client, slug):
    set_turn_state(slug, "generating")
    try:
        r = client.post(f"/api/campaigns/{slug}/file/max_chars",
                        json={"path": "World/premise.md", "max_chars": 5000})
        assert r.status_code == 409
    finally:
        set_turn_state(slug, "idle")


def test_player_ui_write_over_cap_is_allowed(client, slug):
    # Player edits are the override path: the API never caps UI writes.
    r = client.post(f"/api/campaigns/{slug}/file",
                    json={"path": "Characters/big.md", "content": "x" * 5000})
    assert r.status_code == 200
    assert r.json()["size_info"]["pct"] >= 200


# ---------------------------------------------------- dialog rollback (delete)


def _seed_player_dialog(db, content="I do the thing"):
    """Add a player message (timestamped now) plus its turn → (message_id, turn_id)."""
    pid = db.add_message("player", "narrative", content)
    tid = db.create_turn(model="test", player_message_id=pid)
    db.finish_turn(tid, "complete")
    return pid, tid


def _age_campaign_versions(db):
    """Backdate every existing (campaign-creation) version to 2020 so they all
    predate a dialog seeded at 'now' — the creation versions then become the
    natural 'before' state for a revert."""
    db.conn.execute("UPDATE file_versions SET created_at='2020-01-01T00:00:00+00:00'")
    db.conn.commit()


def test_delete_message_requires_confirm(client, slug):
    c = CampaignService().open(slug)
    pid, _ = _seed_player_dialog(c.db)
    c.close()
    r = client.delete(f"/api/campaigns/{slug}/messages/{pid}")
    assert r.status_code == 400


def test_delete_message_404_for_unknown(client, slug):
    r = client.delete(f"/api/campaigns/{slug}/messages/999999?confirm=true")
    assert r.status_code == 404


def test_delete_message_rejects_gm_messages(client, slug, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2000-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    pid, tid = _seed_player_dialog(c.db)
    gid = c.db.add_message("gm", "narrative", "reply", turn_id=tid)
    c.close()
    r = client.delete(f"/api/campaigns/{slug}/messages/{gid}?confirm=true")
    assert r.status_code == 409


def test_delete_message_cascade_reverts_files(client, slug, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2000-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    db, store = c.db, c.store
    path = "World/premise.md"
    base = store.read(path).content
    _age_campaign_versions(db)  # creation files now predate the dialog
    pid, tid = _seed_player_dialog(db)
    gid = db.add_message("gm", "narrative", "reply", turn_id=tid)
    # An archivist-style write AFTER the dialog (a new version, timestamped now).
    store.write(path, base + "\nAfter the dialog.\n", author="gm", op="update", turn_id=tid)
    c.close()

    r = client.delete(f"/api/campaigns/{slug}/messages/{pid}?confirm=true")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["deleted_messages"] == 2
    assert data["deleted_turns"] == 1
    assert path in data["restored_files"]

    c = CampaignService().open(slug)
    assert c.db.get_message(pid) is None
    assert c.db.get_message(gid) is None
    assert c.db.get_turn(tid) is None
    assert c.store.read(path).content == base  # restored to its pre-dialog content
    c.close()


def test_delete_message_removes_file_created_after(client, slug, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2000-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    _age_campaign_versions(c.db)
    pid, tid = _seed_player_dialog(c.db)
    c.db.add_message("gm", "narrative", "reply", turn_id=tid)
    # A file CREATED after the dialog.
    c.store.create("Journal/late_note.md", "A late note.\n", author="gm", turn_id=tid)
    c.close()

    r = client.delete(f"/api/campaigns/{slug}/messages/{pid}?confirm=true")
    assert r.status_code == 200, r.text
    assert "Journal/late_note.md" in r.json()["removed_files"]

    c = CampaignService().open(slug)
    assert not (c.path / "Journal" / "late_note.md").exists()
    c.close()


def test_delete_message_gates_old_untracked_dialog(client, slug, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2999-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    # An old (backdated) player dialog...
    with c.db.conn:
        c.db.conn.execute(
            "INSERT INTO messages (id, turn_id, role, kind, content, image_path, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (9005, None, "player", "narrative", "old dialog", None, "2020-01-01T00:00:00+00:00"))
    # ...with a version written after it, so the range is NOT version-clean.
    c.store.write("World/premise.md",
                  c.store.read("World/premise.md").content + "\nnewer.\n",
                  author="gm", op="update")
    c.close()

    r = client.delete(f"/api/campaigns/{slug}/messages/9005?confirm=true")
    assert r.status_code == 409  # gated: old era + notes written after it


def test_delete_message_version_clean_old_dialog_allowed(client, slug, monkeypatch):
    # Old era, but nothing was written after the dialog → safe to delete.
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2999-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    _age_campaign_versions(c.db)        # all versions at 2020 …
    pid, _ = _seed_player_dialog(c.db)  # … dialog at 'now' → version-clean
    c.close()

    r = client.delete(f"/api/campaigns/{slug}/messages/{pid}?confirm=true")
    assert r.status_code == 200, r.text
    assert r.json()["deleted_messages"] == 1


def test_messages_include_deletable_flag(client, slug, monkeypatch):
    import app.main as m
    monkeypatch.setattr(m, "VERSIONED_ERAS_SINCE", "2000-01-01T00:00:00+00:00")
    c = CampaignService().open(slug)
    pid, tid = _seed_player_dialog(c.db)
    gid = c.db.add_message("gm", "narrative", "reply", turn_id=tid)
    c.close()
    rows = client.get(f"/api/campaigns/{slug}/messages").json()["messages"]
    by_id = {r["id"]: r for r in rows}
    assert by_id[pid]["deletable"] is True
    assert by_id[gid]["deletable"] is False