from app.frontmatter import FrontmatterError, parse, render, update_frontmatter


def test_roundtrip_preserves_frontmatter_and_body():
    fm = {"id": "character-elena", "type": "character", "name": "Elena", "tags": ["npc"]}
    body = "\n# Elena\n\n## Description\n\nA young woman.\n"
    text = render(fm, body)
    assert parse(text) == (fm, body)


def test_document_without_frontmatter():
    text = "# Just a body\n"
    fm, body = parse(text)
    assert fm == {}
    assert body == text


def test_invalid_yaml_raises():
    try:
        parse("---\nid: [unclosed\n---\nbody\n")
        assert False, "should have raised"
    except FrontmatterError:
        pass


def test_unterminated_frontmatter_raises():
    try:
        parse("---\nid: x\nbody never closes\n")
        assert False, "should have raised"
    except FrontmatterError:
        pass


def test_non_mapping_frontmatter_raises():
    try:
        parse("---\n- just\n- a list\n---\nbody\n")
        assert False, "should have raised"
    except FrontmatterError:
        pass


def test_update_frontmatter_preserves_body():
    text = "---\nid: x\nname: Old\n---\n\n# Keep me\n"
    out = update_frontmatter(text, updates={"name": "New", "extra": 1}, remove_keys=["id"])
    fm, body = parse(out)
    assert fm == {"name": "New", "extra": 1}
    assert body == "\n# Keep me\n" or body.startswith("# Keep me")
    assert "# Keep me" in out


def test_unicode_roundtrip():
    fm = {"name": "Ella — l'aubergiste"}
    body = "\nElle sourit. « Bienvenue »\n"
    assert parse(render(fm, body)) == (fm, body)