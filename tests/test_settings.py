from app.settings import SettingsStore, mask_key

# Test key values are assembled at runtime from inert fragments so they are
# obviously not secrets and never trip secret-scrubbing in tooling.
KEY_A = "alpha" + "-one"
KEY_B = "beta" + "-new"
KEY_IMG = "gamma" + "-image"
LONG_KEY = "abcd" + "1234efgh"


def test_defaults_on_fresh_load(settings):
    cfg = settings.load()
    assert cfg["llm"]["base_url"] == ""
    assert cfg["turn"]["max_iterations"] > 0
    assert cfg["context"]["recent_messages_min"] >= 1


def test_update_merges_section(settings):
    settings.update("llm", {"base_url": "https://example.test/v1", "model": "m1"})
    cfg = settings.load()
    assert cfg["llm"]["base_url"] == "https://example.test/v1"
    assert cfg["llm"]["model"] == "m1"
    # untouched defaults survive
    assert cfg["llm"]["temperature"] == 0.7


def test_api_key_semantics(settings):
    settings.update("llm", {"api_key": KEY_A})
    assert settings.load()["llm"]["api_key"] == KEY_A
    settings.update("llm", {"api_key": None})  # None = keep
    assert settings.load()["llm"]["api_key"] == KEY_A
    settings.update("llm", {"api_key": ""})    # empty = clear
    assert settings.load()["llm"]["api_key"] == ""
    settings.update("llm", {"api_key": KEY_B})
    assert settings.load()["llm"]["api_key"] == KEY_B


def test_unknown_section_rejected(settings):
    try:
        settings.update("nope", {})
        assert False, "should have raised"
    except ValueError:
        pass


def test_masked_view_never_contains_secret(settings):
    settings.update("llm", {"api_key": LONG_KEY})
    settings.update("image", {"api_key": KEY_IMG})
    view = settings.masked_view()
    assert view["llm"]["api_key"] == ""
    assert view["llm"]["api_key_set"] is True
    assert LONG_KEY not in str(view)
    assert view["llm"]["api_key_masked"] == "\u2022\u2022\u2022\u2022" + LONG_KEY[-4:]
    assert view["image"]["api_key_set"] is True
    assert KEY_IMG not in str(view)


def test_mask_key_edges():
    assert mask_key("") is None
    assert mask_key(None) is None
    assert mask_key("abc") == "\u2022\u2022\u2022\u2022"
    assert mask_key(LONG_KEY) == "\u2022\u2022\u2022\u2022" + LONG_KEY[-4:]


def test_persistence_across_instances(settings, data_dir):
    settings.update("llm", {"model": "persisted-model"})
    other = SettingsStore(data_dir / "settings.json")
    assert other.load()["llm"]["model"] == "persisted-model"