"""Check which mock responses the general HTTPX plugin changes. Made-up tests, no containers."""

import json
import re
import shutil

import pytest

from auditor.replay.runner import HTTP_PLUGIN

pytest_plugins = ["pytester"]
NEW = "2026-03-10"
PULLS = "/repos/{owner}/{repo}/pulls"
RULE = {
    "api_version": NEW,
    "host": "api.github.com",
    "version_header": "X-GitHub-Api-Version",
    "matches": [
        {"method": "GET", "route": PULLS, "status": 200, "field_path": "[].old"},
        {"method": "GET", "route": PULLS + "/{number}", "status": 200, "field_path": "old"},
        {"method": "GET", "route": "/nested", "status": 200, "field_path": "a.old"},
    ],
}
CLIENTS = {
    "async": """
            async def get():
                async with httpx.AsyncClient(transport=mock, headers=headers) as client:
                    return (await client.get(url)).json()
            data = asyncio.run(get())
    """,
    "sync": """
            with httpx.Client(transport=mock, headers=headers) as client:
                data = client.get(url).json()
    """,
}


@pytest.fixture
def replay(pytester, monkeypatch):
    shutil.copy(HTTP_PLUGIN, pytester.path / "auditor_http_answers.py")
    monkeypatch.setenv("PYTHONPATH", str(pytester.path))
    monkeypatch.setenv("AUDITOR_HTTP", json.dumps(RULE))

    def run(
        mode,
        path="/repos/a/b/pulls/4",
        version=NEW,
        status=200,
        body=None,
        client="async",
        host="api.github.com",
    ):
        body = {"number": 4, "old": "abc"} if body is None else body
        monkeypatch.setenv("AUDITOR_MODE", mode)
        pytester.makepyfile(
            f"""
        import asyncio
        import httpx

        def test_field_is_present():
            mock = httpx.MockTransport(lambda _: httpx.Response({status}, json={body!r}))
            headers = {{"X-GitHub-Api-Version": {version!r}}} if {version!r} else {{}}
            url = "https://{host}{path}"
{CLIENTS[client]}
            assert "old" in str(data)
            """
        )
        return pytester.runpytest_subprocess("-s", "-p", "auditor_http_answers")

    return run


@pytest.mark.parametrize("client", CLIENTS)
def test_control_keeps_the_field_and_omit_removes_it(replay, client):
    control = replay("control", client=client)
    control.assert_outcomes(passed=1)
    control.stdout.fnmatch_lines([f"control {NEW} /repos/a/b/pulls/4 old"])
    change = replay("omit", client=client)
    change.assert_outcomes(failed=1)
    change.stdout.fnmatch_lines([f"omit {NEW} /repos/a/b/pulls/4 old"])


@pytest.mark.parametrize(
    ("path", "body", "times"),
    [
        ("/repos/a/b/pulls", [{"old": 1}, {"old": None}, {"new": 1}], 2),
        ("/nested", {"a": {"old": 1}}, 1),
    ],
)
def test_every_place_the_rule_names_is_changed(replay, path, body, times):
    result = replay("omit", path=path, body=body)
    result.assert_outcomes(failed=1)
    assert sum(line.startswith(f"omit {NEW} {path} ") for line in result.outlines) == times


@pytest.mark.parametrize(
    "request_details",
    [
        {"path": "/repos/a/b/issues/4"},
        {"path": "/repos/a/b/pulls/4/files"},
        {"version": "2022-11-28"},
        {"status": 404},
        {"path": "/repos/a/b/pulls", "body": {"old": 1}},
    ],
    ids=["wrong route", "longer route", "wrong version", "wrong status", "not a list"],
)
def test_other_answers_stay_as_they_are(replay, request_details):
    result = replay("omit", **request_details)
    result.assert_outcomes(passed=1)
    assert not [line for line in result.outlines if line.startswith("omit ")]


@pytest.mark.parametrize(
    ("details", "said"),
    [
        ({"host": "github.invalid"}, ["other host github.invalid"]),
        ({"version": "2022-11-28"}, ["other version 2022-11-28"]),
        ({"version": None}, ["unclear version none"]),
        ({"version": "2099-01-01"}, ["unclear version 2099-01-01"]),
        ({"version": "2022-02-30"}, ["unclear version 2022-02-30"]),
        ({"version": "2022-11-28, 2022-11-28"}, ["unclear version unreadable"]),
        ({"version": None, "body": {"number": 4}}, []),
        ({"version": None, "status": 404}, []),
        (
            {"host": "github.invalid", "version": None},
            ["other host github.invalid", "unclear version none"],
        ),
        (
            {"host": "github.invalid", "version": "2022-11-28"},
            ["other host github.invalid", "other version 2022-11-28"],
        ),
        ({"host": "github.invalid", "body": {"data": {"old": 1}}}, ["other host github.invalid"]),
        ({"host": "git~hub.invalid"}, ["other host unreadable"]),
        ({"host": "github.invalid", "body": {"number": 4}}, []),
        ({"host": "github.invalid", "path": "/repos/a/b/issues/4"}, []),
    ],
    ids=[
        "another host",
        "an older version",
        "no version",
        "a newer version",
        "a date that does not exist",
        "two versions",
        "no version, without the field",
        "no version, another status",
        "another host and no version",
        "another host and an older version",
        "another host, a deep copy",
        "a strange host",
        "another host, without the field",
        "another route",
    ],
)
def test_the_right_route_with_another_host_or_version_is_reported(replay, details, said):
    """Host and version are two questions. Only a clearly older version of the API itself is no
    doubt, because GitHub still sends the field there."""
    result = replay("omit", **details)
    assert [line for line in result.outlines if line.startswith(("other ", "unclear "))] == said
    assert not [line for line in result.outlines if line.startswith("omit ")]


@pytest.mark.parametrize("mode", ["control", "omit"])
@pytest.mark.parametrize(
    ("path", "body", "unread"),
    [
        ("/repos/a/b/pulls/4", {"number": 4}, False),
        ("/repos/a/b/pulls/4", {"note": "old"}, False),
        ("/repos/a/b/pulls/4", {"old": 1}, False),
        ("/repos/a/b/pulls/4", {"old": 1, "base": {"old": 2}}, True),
        ("/repos/a/b/pulls/4", {"old": 1, "all": [{"base": [{"old": None}]}]}, True),
        ("/repos/a/b/pulls", [{"old": 1}, {"old": 2}], False),
        ("/repos/a/b/pulls", [{"old": 1}, {"base": {"old": 2}}], True),
        ("/repos/a/b/pulls/4", {"data": [{"old": 1}]}, True),
        ("/repos/a/b/pulls", {"old": 1}, True),
        ("/repos/a/b/pulls", [], False),
        ("/nested", {"old": 1}, True),
    ],
    ids=[
        "gone",
        "a value",
        "taken out",
        "a copy is left",
        "a deep copy is left",
        "taken out of a list",
        "a copy is left in a list",
        "packed",
        "no list",
        "empty list",
        "other place",
    ],
)
def test_a_field_in_a_place_that_the_rule_does_not_name_is_reported(
    replay, mode, path, body, unread
):
    """The app can read it there. What counts is the answer after everything was taken out, not
    whether something was taken out."""
    result = replay(mode, path=path, body=body)
    said = [line for line in result.outlines if line.startswith("unread ")]
    assert said == ([f"unread GET {path}"] if unread else [])


LITERAL = [
    ("", "name[old]"),
    ("[].", "name[old]"),
    ("a.[].b.", "name[old]"),
    ("", "old]"),
    ("", "[old"),
    ("[].", "old[]"),
    ("", "[old].[]x"),
]


@pytest.mark.parametrize("left", [True, False], ids=["a copy is left", "every copy is gone"])
@pytest.mark.parametrize(("place", "name"), LITERAL)
def test_brackets_in_a_key_are_part_of_its_name(replay, monkeypatch, name, place, left):
    """Only a part that is [] and nothing else means a list."""
    path = "/repos/a/b/pulls/4"
    match = {"method": "GET", "route": path, "status": 200, "field_path": place + name}
    monkeypatch.setenv("AUDITOR_HTTP", json.dumps(RULE | {"matches": [match]}))
    *around, last = name.split(".")
    field = {last: "old"}
    for key in around:
        field = {key: field}
    body = {"": field, "[].": [field], "a.[].b.": {"a": [{"b": field}]}}[place]
    copy = {"data": [{last: "old"}]} if left else {"data": [{"other": "old"}]}
    body = [*body, copy] if isinstance(body, list) else body | copy
    result = replay("omit", path=path, body=body)
    result.assert_outcomes(passed=1)
    changed = [line for line in result.outlines if line.startswith("omit ")]
    assert changed == [f"omit {NEW} {path} {place}{name}"]
    said = [line for line in result.outlines if line.startswith("unread ")]
    assert said == ([f"unread GET {path}"] if left else [])


def asked(result):
    return [line for line in result.outlines if line.startswith("request ")]


def test_every_request_is_logged_with_a_digest(replay):
    (line,) = asked(replay("control"))
    assert re.fullmatch(r"request GET /repos/a/b/pulls/4 200 [0-9a-f]{16}", line)


@pytest.mark.parametrize(
    "other",
    [
        {"path": "/repos/a/b/pulls/4?key=secret"},
        {"host": "github.invalid"},
        {"version": "2022-11-28"},
    ],
    ids=["query", "host", "version"],
)
def test_the_digest_tells_requests_to_one_path_apart_and_shows_nothing(replay, other):
    first, again, changed = asked(replay("control")), asked(replay("omit")), replay("omit", **other)
    assert first == again
    (line,) = asked(changed)
    assert line != first[0]
    assert line.rpartition(" ")[0] == first[0].rpartition(" ")[0]


@pytest.mark.parametrize("mode", ["control", "omit"])
@pytest.mark.parametrize(
    ("answer", "text", "unread"),
    [
        ("200", "", False),
        ("200, text=TEXT", " \r\n", False),
        ("200, text=TEXT", "<html>", True),
        ("200, text=TEXT", '{"old": 1} {"old": 2}', True),
        ("200, text=TEXT", r'{"new": 1} {"\\u006fld": 2}', True),
        ("200, text=TEXT", "eyJvbGQiOiAxfQ==", True),
        ("200, text=TEXT", '{"old": NaN}', True),
        ("200, text=TEXT", "[" * 200_000, True),
        ("200, stream=Pieces()", "<html>", True),
        ("404, text=TEXT", '{"old": 1} {"old": 2}', False),
        ("404, stream=Pieces()", "<html>", False),
    ],
    ids=[
        "empty",
        "only spaces",
        "not JSON",
        "two objects",
        "an escaped name",
        "a packed text",
        "JSON that nobody may send",
        "too deep to read",
        "a stream nobody read",
        "a status without a rule",
        "a stream without a rule",
    ],
)
def test_an_answer_that_cannot_be_read_as_json_reaches_the_app(
    pytester, replay, mode, answer, text, unread
):
    """The plugin once raised its own error here, so the control step failed because of us. The log
    names every such answer that is not empty. Only the app knows how it reads one, so nothing in
    the text can show that the field is not in it."""
    replay(mode)  # Only to set the plugin up.
    pytester.makepyfile(
        f"""
        import asyncio
        import httpx

        TEXT = {text!r}

        class Pieces(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield TEXT.encode()

        def test_the_app_copes_with_it():
            async def get():
                mock = httpx.MockTransport(lambda _: httpx.Response({answer}))
                headers = {{"X-GitHub-Api-Version": {NEW!r}}}
                async with httpx.AsyncClient(transport=mock, headers=headers) as client:
                    return await client.get("https://api.github.com/repos/a/b/pulls/4")

            assert asyncio.run(get()).text == TEXT
        """
    )
    result = pytester.runpytest_subprocess("-s", "-p", "auditor_http_answers")
    result.assert_outcomes(passed=1)
    assert not [line for line in result.outlines if line.startswith(f"{mode} ")]
    said = [line for line in result.outlines if line.startswith("unread ")]
    assert said == (["unread GET /repos/a/b/pulls/4"] if unread else [])


@pytest.mark.parametrize("client", CLIENTS)
@pytest.mark.parametrize("mode", ["control", "omit"])
def test_an_answer_from_an_own_transport_class_is_named_but_not_changed(
    pytester, replay, mode, client
):
    """The client gets it without HTTPX's own fake. With the field in place it is no doubt."""
    replay(mode)  # Only to set the plugin up.
    pytester.makepyfile(
        f"""
        import asyncio
        import httpx

        class Own(httpx.BaseTransport, httpx.AsyncBaseTransport):
            def handle_request(self, request):
                return httpx.Response(200, json={{"old": "abc"}})

            async def handle_async_request(self, request):
                return self.handle_request(request)

        def test_the_field_is_still_there():
            mock = Own()
            headers = {{"X-GitHub-Api-Version": {NEW!r}}}
            url = "https://api.github.com/repos/a/b/pulls/4"
{CLIENTS[client]}
            assert data == {{"old": "abc"}}
        """
    )
    result = pytester.runpytest_subprocess("-s", "-p", "auditor_http_answers")
    result.assert_outcomes(passed=1)
    assert len(asked(result)) == 1
    assert not [line for line in result.outlines if line.startswith(f"{mode} ")]
    said = [line for line in result.outlines if line.startswith("unread ")]
    assert said == (["unread GET /repos/a/b/pulls/4"] if mode == "omit" else [])
