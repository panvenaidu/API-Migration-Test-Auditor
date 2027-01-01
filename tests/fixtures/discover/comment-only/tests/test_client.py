"""Made-up test. Its fake answer has no merge commit field."""

from app.client import is_merged


def test_is_merged_reads_the_flag():
    # The fake used to carry merge_commit_sha. It was dropped with the new version.
    pull = {"number": 4, "merged": True}
    assert is_merged(lambda path, headers: pull, "fixture", "repo", 4)
