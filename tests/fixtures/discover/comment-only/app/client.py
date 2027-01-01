"""Made-up app code. Checks whether a pull request was merged."""

API_VERSION = "2026-03-10"
HEADERS = {"X-GitHub-Api-Version": API_VERSION}


def is_merged(get, owner, repo, number):
    pull = get(f"/repos/{owner}/{repo}/pulls/{number}", headers=HEADERS)
    # merge_commit_sha is gone in 2026-03-10, so only the merged flag is read.
    return pull["merged"]
