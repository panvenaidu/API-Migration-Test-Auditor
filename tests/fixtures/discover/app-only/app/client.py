"""Made-up app code. Reads the merge commit of a pull request."""

API_VERSION = "2026-03-10"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": API_VERSION}


def merge_sha(get, owner, repo, number):
    pull = get(f"/repos/{owner}/{repo}/pulls/{number}", headers=HEADERS)
    return pull["merge_commit_sha"]
