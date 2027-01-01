"""Made-up test. Its fake answer has no merge commit field."""

from app.client import merge_sha


def test_merge_sha_is_missing_for_an_open_pull():
    pull = {"number": 4, "merged": False}
    try:
        merge_sha(lambda path, headers: pull, "fixture", "repo", 4)
    except KeyError:
        return
    raise AssertionError("expected a KeyError")
