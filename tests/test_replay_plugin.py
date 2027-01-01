"""Check which mock responses the Plotroom plugin changes. Uses made-up tests, no containers."""

from pathlib import Path

import pytest

pytest_plugins = ["pytester"]
PLUGIN_FOLDER = Path(__file__).parents[1] / "cases" / "plotroom-483"
NEW = "2026-03-10"


@pytest.fixture
def replay(pytester, monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(PLUGIN_FOLDER))

    def run(mode, path="/repos/a/b/pulls/4", version=NEW, status=200, body=None):
        body = {"number": 4, "merge_commit_sha": "abc"} if body is None else body
        pytester.makepyfile(
            f"""
            import asyncio
            import httpx

            async def get():
                mock = httpx.MockTransport(lambda _: httpx.Response({status}, json={body!r}))
                headers = {{"X-GitHub-Api-Version": {version!r}}}
                async with httpx.AsyncClient(transport=mock, headers=headers) as client:
                    return (await client.get("https://api.github.com{path}")).json()

            def test_field_is_present():
                data = asyncio.run(get())
                assert "merge_commit_sha" in str(data)
            """
        )
        return pytester.runpytest_subprocess("-p", "replay", "--replay", mode)

    return run


def test_control_keeps_the_field_and_omit_removes_it(replay):
    replay("control").assert_outcomes(passed=1)
    replay("omit").assert_outcomes(failed=1)


def test_every_item_of_a_list_is_changed(replay):
    body = [{"merge_commit_sha": "abc"}, {"merge_commit_sha": "def"}]
    replay("omit", path="/repos/a/b/pulls", body=body).assert_outcomes(failed=1)


@pytest.mark.parametrize(
    "request_details",
    [
        {"path": "/repos/a/b/issues/4"},
        {"path": "/repos/a/b/pulls/4/files"},
        {"version": "2022-11-28"},
        {"status": 404},
        {"body": {"message": "no merge_commit_sha field here"}},
    ],
    ids=["wrong route", "longer route", "wrong version", "wrong status", "field absent"],
)
def test_no_match_is_inconclusive_even_though_the_test_passes(replay, request_details):
    result = replay("omit", **request_details)
    result.assert_outcomes(passed=1, errors=1)
    result.stdout.fnmatch_lines(["*This replay is inconclusive.*"])
