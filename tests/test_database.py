from app.database import CampaignDB


def test_fresh_db_has_schema_and_version(db):
    assert db.get_meta("schema_version") == "1"
    tables = {r["name"] for r in db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    for required in ("meta", "turns", "messages", "tool_calls", "file_versions", "changes", "images"):
        assert required in tables


def test_schema_migrations_are_idempotent(db):
    db.migrate()
    db.migrate()
    assert db.get_meta("schema_version") == "1"


def test_messages_persist_across_reopen(db, tmp_path):
    db.add_message("player", "narrative", "I look around.")
    db.add_message("gm", "narrative", "The room is quiet.")
    path = db.path
    db.close()
    db2 = CampaignDB(path)
    msgs = db2.messages()
    assert [m["content"] for m in msgs] == ["I look around.", "The room is quiet."]
    assert db2.last_message_id() == 2
    db2.close()


def test_messages_after_id(db):
    db.add_message("player", "narrative", "one")
    db.add_message("gm", "narrative", "two")
    db.add_message("player", "narrative", "three")
    assert [m["content"] for m in db.messages(after_id=1)] == ["two", "three"]


def test_turn_lifecycle(db):
    tid = db.create_turn(model="test-model")
    assert db.get_turn(tid)["status"] == "running"
    db.finish_turn(tid, "complete", tokens_in=100, tokens_out=50, tool_calls=2, iterations=1)
    row = db.get_turn(tid)
    assert row["status"] == "complete"
    assert row["tokens_in"] == 100 and row["tool_call_count"] == 2


def test_interrupted_turn_recovery(data_dir):
    path = data_dir / "recovery.db"
    db = CampaignDB(path)
    db.set_turn_state("generating")
    db.create_turn(model="m")
    db.add_message("player", "narrative", "hello")
    db.close()

    # Simulate an application crash: reopen and recover.
    db2 = CampaignDB(path)
    n = db2.recover_interrupted_turns()
    assert n == 1
    assert db2.turn_state == "idle"
    turns = db2.conn.execute("SELECT status FROM turns").fetchall()
    assert turns[0]["status"] == "interrupted"
    # committed messages survive
    assert [m["content"] for m in db2.messages()] == ["hello"]
    db2.close()


def test_versions_and_restore(db):
    vid = db.add_version("Characters/x.md", "old content", "h1", "gm", "update", turn_id=None)
    db.add_version("Characters/x.md", "new content", "h2", "player", "update")
    vs = db.versions("Characters/x.md")
    assert len(vs) == 2
    assert vs[0]["author"] == "player"  # newest first
    assert db.version_content(vid) == "old content"


def test_change_log(db):
    db.add_change("gm", "create", "Places/inn.md", "the inn appears", turn_id=3)
    rows = db.changes(turn_id=3)
    assert len(rows) == 1
    assert rows[0]["op"] == "create"
    assert rows[0]["path"] == "Places/inn.md"


def test_tool_call_log(db):
    tid = db.create_turn(model="m")
    db.add_tool_call(tid, 1, "call_1", "read_memory_file", "{}", "ok", True)
    db.add_tool_call(tid, 2, "call_2", "bad_tool", "{}", "unknown tool", False)
    rows = db.tool_calls_for_turn(tid)
    assert [r["name"] for r in rows] == ["read_memory_file", "bad_tool"]
    assert rows[1]["ok"] == 0


def test_turn_state_validation(db):
    db.set_turn_state("applying_changes")
    assert db.turn_state == "applying_changes"
    try:
        db.set_turn_state("bogus")
        assert False, "should have raised"
    except AssertionError:
        pass