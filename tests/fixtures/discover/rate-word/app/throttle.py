"""Made-up app code. Spaces out calls to GitHub. Never asks for the rate limit."""

API_VERSION = "2026-03-10"
HEADERS = {"X-GitHub-Api-Version": API_VERSION}


class Throttle:
    retry_rate = 0.5

    def __init__(self, rate):
        self.rate = rate

    def wait_seconds(self):
        return 1 / self.rate


def list_issues(get, owner, repo):
    return get(f"/repos/{owner}/{repo}/issues", headers=HEADERS)
