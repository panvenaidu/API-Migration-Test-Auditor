"""Announce merged pull requests."""

HEADERS = {"X-GitHub-Api-Version": "2026-03-10"}


def title(get, number):
    return get(f"/repos/fixture/repo/pulls/{number}", HEADERS)["title"]


def announce(get, number):
    pull = get(f"/repos/fixture/repo/pulls/{number}", HEADERS)
    commit = pull.get("merge_commit_sha")
    if not commit:
        events = get(f"/repos/fixture/repo/issues/{number}/events", HEADERS)
        commit = next((e["commit_id"] for e in events if e["event"] == "merged"), None)
    return f"Merged as {commit}" if commit else "Not merged"
