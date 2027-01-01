"""Made-up test. Its fake answer still has merge_commit_sha."""

from app.client import merge_sha


def test_merge_sha_reads_the_pull():
    pull = {"number": 4, "merged": True, "merge_commit_sha": "b" * 40}
    assert merge_sha(lambda path, headers: pull, "fixture", "repo", 4) == "b" * 40
