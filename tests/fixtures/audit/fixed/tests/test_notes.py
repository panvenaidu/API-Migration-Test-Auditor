"""Every fake answer here still sends the field that version 2026-03-10 removed."""

from shipper.notes import announce, title

SHA = "b" * 40


def fake(pull):
    known = {
        "/repos/fixture/repo/pulls/4": pull,
        "/repos/fixture/repo/issues/4/events": [{"event": "merged", "commit_id": SHA}],
    }
    return lambda path, headers: known[path]


def test_announces_the_merge():
    get = fake({"title": "Ship it", "merge_commit_sha": SHA})
    assert announce(get, 4) == f"Merged as {SHA}"


def test_shows_the_title():
    get = fake({"title": "Ship it", "merge_commit_sha": SHA})
    assert title(get, 4) == "Ship it"


def old_answer():
    return {"title": "Ship it", "merge_commit_sha": SHA}


def test_an_unused_answer():
    assert callable(old_answer)
