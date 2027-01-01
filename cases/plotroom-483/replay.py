"""One documented GitHub REST change, applied only to HTTPX mock responses."""
import re

import httpx
import pytest

VERSION = "2026-03-10"
FIELD = "merge_commit_sha"
PULLS = re.compile(r"/repos/[^/]+/[^/]+/pulls(?:/\d+)?")


def pytest_addoption(parser):
    parser.addoption("--replay", choices=["control", "omit"], required=True)


@pytest.fixture(autouse=True)
def replay_response(monkeypatch, pytestconfig):
    mode = pytestconfig.getoption("--replay")
    original = httpx.MockTransport.handle_async_request
    matches = 0

    async def handle(transport, request):
        nonlocal matches
        response = await original(transport, request)
        if not (
            request.method == "GET"
            and request.url.host == "api.github.com"
            and PULLS.fullmatch(request.url.path)
            and request.headers.get("x-github-api-version") == VERSION
            and response.status_code == 200
        ):
            return response
        data = response.json()
        for item in data if isinstance(data, list) else [data]:
            if FIELD in item:
                matches += 1
                print(f"{mode} {VERSION} {request.url.path} {FIELD}")
                if mode == "omit":
                    del item[FIELD]
        # Use the same JSON round trip in both arms so encoding cannot explain the result.
        headers = [(k, v) for k, v in response.headers.multi_items()
                   if k not in ("content-length", "content-encoding")]
        return httpx.Response(200, headers=headers, json=data, request=request)

    monkeypatch.setattr(httpx.MockTransport, "handle_async_request", handle)
    yield
    if not matches:
        pytest.fail("No matching mock field found. This replay is inconclusive.")
