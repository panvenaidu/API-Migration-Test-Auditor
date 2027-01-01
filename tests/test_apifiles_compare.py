import copy
import hashlib
import io
import json
from email.message import Message
from http.client import HTTPResponse, IncompleteRead
from pathlib import Path

import pytest

from auditor import cli
from auditor.apifiles import compare as compare_module
from auditor.apifiles.compare import Comparison, Schemas, compare, field_name, named_in, run
from auditor.evidence.notes import Corpus, Note
from auditor.records import load_record

ROOT = Path(__file__).parents[1]
SAVED = Comparison.model_validate_json((ROOT / "evaluation/api-files/comparison.json").read_bytes())
RULES = [load_record(path.read_bytes()) for path in (ROOT / "rules/github").glob("*.json")]

# The 12 notes about removed response fields, read by hand. Note 20 names no field.
NOTES = {
    1: {"rate"},
    5: {"use_squash_pr_title_as_default"},
    6: {"authorizations_url"},
    8: {"history", "forks"},
    10: {"secret_scanning_push_protection_custom_link_enabled"},
    12: {"has_downloads"},
    18: {"hub_url"},
    19: {"cvss"},
    22: {"merge_commit_sha"},
    24: {"assignee"},
    26: {"bundle"},
}


def saved(field):
    return next(item for item in SAVED.removed if item.field == field)


def thing(**properties):
    return {"type": "object", "properties": properties}


def api(schema, route="/things", status="200", method="get", **schemas):
    """A made-up API file with one answer."""
    answer = {"description": "OK", "content": {"application/json": {"schema": schema}}}
    return {
        "openapi": "3.0.3",
        "info": {"title": "Things", "version": "1"},
        "paths": {route: {method: {"responses": {status: answer}}}},
        "components": {"schemas": schemas},
    }


def removed(older, newer, notes=()):
    found, _, _ = compare(older, newer, list(notes))
    return {item.field: item for item in found}


def paths(older, newer):
    return {path for item in removed(older, newer).values() for path in item.paths}


TEXT = {"type": "string"}


# The saved comparison of GitHub's real files.


@pytest.mark.parametrize("number", NOTES)
def test_every_note_about_a_removed_field_is_found(number):
    for field in NOTES[number]:
        links = [link for link in saved(field).notes if link.number == number]
        assert links and links[0].names_field and links[0].both


def test_the_note_that_names_no_field_is_found_by_its_endpoints():
    fields = [item.field for item in SAVED.removed if any(n.number == 20 for n in item.notes)]
    assert "watchers_count" in fields and len(fields) == 54


def test_no_removed_field_is_without_a_note():
    assert [item.field for item in SAVED.removed if not item.notes] == []


def test_the_two_hand_written_rules_are_rebuilt():
    by_hand = [rule for rule in RULES if "pull-merge" in rule.id or "rate-limit" in rule.id]
    assert len(by_hand) == 2
    for rule in by_hand:
        field = field_name(rule.matches[0].field_path)
        found = {(a, path) for path, answers in saved(field).paths.items() for a in answers}
        wanted = {(f"{m.method} {m.route} {m.status}", m.field_path) for m in rule.matches}
        assert wanted <= found
        if field == "rate":
            assert wanted == found


def test_the_nine_event_endpoints_never_had_merge_commit_sha_in_the_files():
    (link,) = saved("merge_commit_sha").notes
    assert (len(link.both), len(link.notes_only), len(link.files_only)) == (11, 9, 3)
    assert {item.reason for item in link.notes_only} == {
        "the older file does not have the field here"
    }


# How the comparison works, on made-up files.


def test_a_removed_field_is_found_and_a_kept_one_is_not():
    assert paths(api(thing(a=TEXT, b=TEXT)), api(thing(b=TEXT))) == {"a"}


def test_the_same_file_twice_shows_nothing():
    file = api(thing(a=TEXT, b=thing(c=TEXT)))
    assert paths(file, copy.deepcopy(file)) == set()


def test_an_added_field_is_not_a_removed_one():
    assert paths(api(thing(a=TEXT)), api(thing(a=TEXT, b=TEXT))) == set()


@pytest.mark.parametrize(
    ("wrap", "expected"),
    [
        (lambda s: {"type": "array", "items": s}, "[].a"),
        (lambda s: thing(items={"type": "array", "items": s}), "items.[].a"),
        (lambda s: thing(digests={"type": "object", "additionalProperties": s}), "digests.*.a"),
        (lambda s: {"allOf": [thing(z=TEXT), s]}, "a"),
        (lambda s: {"oneOf": [thing(z=TEXT), s]}, "a"),
        (lambda s: {"anyOf": [s, thing(z=TEXT)]}, "a"),
    ],
)
def test_fields_are_found_in_every_kind_of_schema(wrap, expected):
    older, newer = thing(a=TEXT, b=TEXT), thing(b=TEXT)
    assert paths(api(wrap(older)), api(wrap(newer))) == {expected}


def test_only_the_object_is_reported_when_all_of_it_is_gone():
    older = api(thing(rate=thing(limit=TEXT, used=TEXT), b=TEXT))
    assert paths(older, api(thing(b=TEXT))) == {"rate"}


def test_a_field_that_another_form_of_the_answer_still_has_is_not_reported():
    older = api({"oneOf": [thing(a=TEXT), thing(a=TEXT, b=TEXT)]})
    newer = api({"oneOf": [thing(z=TEXT), thing(a=TEXT, b=TEXT)]})
    assert paths(older, newer) == set()


def test_a_field_that_stays_in_another_place_is_noted():
    older = api(thing(assignee=TEXT, issue=thing(assignee=TEXT)))
    newer = api(thing(assignee=TEXT, issue=thing(id=TEXT)))
    found = removed(older, newer)["assignee"]
    assert found.paths == {"issue.assignee": ["GET /things 200"]}
    assert found.still_there == ["GET /things 200"]


def test_a_schema_that_contains_itself_does_not_loop():
    reference = {"$ref": "#/components/schemas/node"}
    older = api(reference, node=thing(parent=reference, a=TEXT))
    newer = api(reference, node=thing(parent=reference))
    assert "a" in paths(older, newer)


def test_schemas_that_contain_each_other_give_the_same_fields_in_any_order():
    a, b = ({"$ref": f"#/components/schemas/{name}"} for name in "ab")
    schemas = {"a": thing(b=b, x=TEXT), "b": thing(a=a, y=TEXT)}
    first, second = (api(a, **schemas) for _ in range(2))
    for file, order in ((first, (a, b)), (second, (b, a))):
        file["paths"] = {}
        for schema in order:
            route = "/" + schema["$ref"][-1]
            file["paths"][route] = api(schema, route)["paths"][route]
    assert Schemas(first).answers() == Schemas(second).answers()
    assert paths(first, second) == set()


def test_a_reference_to_only_itself_is_refused():
    loop = {"$ref": "#/components/schemas/loop"}
    with pytest.raises(ValueError, match="only refers to itself"):
        Schemas(api(loop, loop=loop)).resolve(loop)
    with pytest.raises(ValueError, match="itself as its first form"):
        Schemas(api(loop, loop={"allOf": [loop]})).sample(loop)


def test_a_made_up_value_for_an_object_that_requires_itself():
    node = {"$ref": "#/components/schemas/node"}
    schema = {**thing(parent=node, a=TEXT), "required": ["parent", "a"]}
    assert Schemas(api(node, node=schema)).sample(node) == {"a": "example"}


@pytest.mark.parametrize(
    ("kind", "value"),
    [(["null", "integer"], 1), (["string", "null"], "example"), (["null"], "example")],
)
def test_a_made_up_value_when_several_types_are_allowed(kind, value):
    assert Schemas({}).sample({"type": kind}) == value


def test_fields_are_reported_when_a_list_becomes_something_else():
    older = api(thing(items={"type": "array", "items": thing(a=TEXT)}))
    assert paths(older, api(thing(items=TEXT))) == {"items.[].a"}


def test_failed_answers_are_left_out():
    assert paths(api(thing(a=TEXT), status="404"), api(thing(), status="404")) == set()


def test_an_answer_that_is_gone_is_listed_and_not_called_a_removed_field():
    found, count, missing = compare(api(thing(a=TEXT)), api(thing(a=TEXT), status="202"), [])
    assert (found, count, missing) == ([], 0, ["GET /things 200"])


def test_a_reference_outside_the_file_is_refused():
    with pytest.raises(ValueError, match="only references inside the file"):
        Schemas(api({"$ref": "other.json#/x"})).answers()


# Notes.


def note(title, *endpoints, body=""):
    return Note(number=1, title=title, body=body, endpoints=list(endpoints))


def test_a_note_and_the_files_can_each_list_endpoints_the_other_lacks():
    older = api(thing(a=TEXT, b=TEXT), "/x/{id}")
    newer = api(thing(b=TEXT), "/x/{id}")
    for file in (older, newer):
        file["paths"]["/y"] = api(thing(b=TEXT), "/y")["paths"]["/y"]
    answer = api(thing(a=TEXT), "/kept")["paths"]["/kept"]
    older["paths"]["/kept"] = newer["paths"]["/kept"] = answer
    listed = note("Remove `a`", "GET /x/{name}", "GET /y", "GET /kept", "GET /none")
    (link,) = removed(older, newer, [listed])["a"].notes
    assert link.both == ["GET /x/{id}"]
    assert {item.endpoint: item.reason for item in link.notes_only} == {
        "GET /y": "the older file does not have the field here",
        "GET /kept": "the newer file still has the field here",
        "GET /none": "the older file does not have this endpoint",
    }


@pytest.mark.parametrize(
    ("older", "newer", "reason"),
    [
        # Only the status changed. The field is in both files.
        (api(thing(a=TEXT)), api(thing(a=TEXT), status="201"), "the newer file still has"),
        # The object around the field is gone, and the field with it.
        (api(thing(box=thing(a=TEXT))), api(thing()), "something larger"),
        # The whole answer is gone.
        (api(thing(a=TEXT)), api(thing(b=TEXT), status="201"), "something larger"),
    ],
)
def test_the_reason_fits_when_the_field_did_not_go_alone(older, newer, reason):
    for file, schema in ((older, thing(a=TEXT)), (newer, thing())):
        file["paths"]["/x"] = api(schema, "/x")["paths"]["/x"]
    (link,) = removed(older, newer, [note("Remove `a`", "GET /x", "GET /things")])["a"].notes
    (only,) = link.notes_only
    assert only.endpoint == "GET /things" and only.reason.startswith(reason)


@pytest.mark.parametrize(
    ("title", "endpoint", "linked"),
    [
        ("Remove `a`", "GET /things", True),
        ("Remove `other`", "GET /things", False),  # It names another field.
        ("Remove `a`", "GET /else", False),  # The right name on another endpoint.
        ("Remove details", "GET /things", True),  # It names no field, but the endpoints fit.
    ],
)
def test_which_notes_belong_to_a_field(title, endpoint, linked):
    found = removed(api(thing(a=TEXT)), api(thing()), [note(title, endpoint)])["a"]
    assert bool(found.notes) is linked


def test_names_come_from_backticks_and_quotes():
    assert named_in(note('Remove "assignee"', body="Use `resources.core`, not `rate`.")) == {
        "assignee",
        "rate",
    }


# The command.


def serve(monkeypatch, files, final=None):
    def urlopen(url, timeout):
        response = io.BytesIO(next(data for name, data in files.items() if name in url))
        response.url = final or url
        response.headers = Message()
        response.chunked = False
        return response

    monkeypatch.setattr(compare_module.urllib.request, "urlopen", urlopen)


def corpus(tmp_path, digest):
    file = tmp_path / "notes.json"
    listed = Corpus(
        api_version="2",
        source_url="https://example.com/changelog",
        source_sha256=digest,
        notes=[note("Remove `a`", "GET /things")],
    )
    file.write_text(listed.model_dump_json())
    return file


def test_the_command_saves_the_comparison_with_the_digest_of_each_file(
    monkeypatch, tmp_path, capsys
):
    older, newer = (json.dumps(api(schema)).encode() for schema in (thing(a=TEXT), thing()))
    serve(monkeypatch, {".1.json": older, ".2.json": newer, "changelog": b"notes"})
    notes = corpus(tmp_path, hashlib.sha256(b"notes").hexdigest())
    out = tmp_path / "out" / "comparison.json"
    assert run("1", "2", "0" * 40, notes, out) == 0
    written = Comparison.model_validate_json(out.read_bytes())
    assert written.older.sha256 == hashlib.sha256(older).hexdigest()
    assert "0" * 40 in written.newer.url
    assert [item.field for item in written.removed] == ["a"]
    assert "1 removed fields in 1 answers" in capsys.readouterr().out


def test_the_command_refuses_changed_notes_and_the_wrong_version(monkeypatch, tmp_path, capsys):
    serve(monkeypatch, {"changelog": b"other"})
    notes = corpus(tmp_path, "0" * 64)
    out = tmp_path / "comparison.json"
    assert run("1", "2", "0" * 40, notes, out) == 1
    assert "expected sha256" in capsys.readouterr().err
    assert run("1", "3", "0" * 40, notes, out) == 1
    assert "has notes for 2, not 3" in capsys.readouterr().err
    assert not out.exists()


def test_a_download_without_https_or_too_large_is_refused(monkeypatch):
    serve(monkeypatch, {"file": b"12345"}, final="http://example.com/file")
    with pytest.raises(ValueError, match="without https"):
        compare_module.download("https://example.com/file")
    serve(monkeypatch, {"file": b"12345"})
    monkeypatch.setattr(compare_module, "LARGEST", 4)
    with pytest.raises(ValueError, match="larger than 4 bytes"):
        compare_module.download("https://example.com/file")
    monkeypatch.setattr(compare_module, "LARGEST", 5)
    assert compare_module.download("https://example.com/file")[0] == b"12345"


@pytest.mark.parametrize("version", ["../../main", "2026-3-10", "2026-03-10/x", "2026-03-10\n"])
def test_a_version_must_be_a_date(version, capsys):
    with pytest.raises(SystemExit):
        cli.main(["compare", "2022-11-28", version, "--revision", "0" * 40])
    assert "must be a date" in capsys.readouterr().err


@pytest.mark.parametrize("place", ["older", "newer"])
@pytest.mark.parametrize(
    "version",
    [
        "2026-99-99",
        "2026-13-01",
        "2026-00-10",
        "2026-01-00",
        "2026-02-29",
        "2026-04-31",
        "1900-02-29",
        "0000-01-01",
        "",
        " ",
        "latest",
        "20260310",
        "2026/03/10",
        "10-03-2026",
        "2026-W11-2",
        "2026-03-10T00:00:00",
        " 2026-03-10",
        "2026-03-10 ",
        "２０２６-03-10",
    ],
)
def test_a_wrong_date_is_refused_before_anything_is_read_or_downloaded(
    monkeypatch, tmp_path, capsys, version, place
):
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        raise OSError("no network in this test")

    monkeypatch.setattr(compare_module.urllib.request, "urlopen", urlopen)
    versions = {"older": "2022-11-28", "newer": "2026-03-10"} | {place: version}
    folder = tmp_path / "comparison"
    command = ["compare", *versions.values(), "--revision", "0" * 40, "--folder", str(folder)]
    with pytest.raises(SystemExit) as stopped:
        cli.main(command)
    assert stopped.value.code == 2
    error = capsys.readouterr().err
    assert f"argument {place}: must be a date such as 2026-03-10" in error
    assert not asked
    assert not folder.exists()


@pytest.mark.parametrize(
    ("older", "newer"),
    [
        ("2022-11-28", "2026-03-10"),
        ("2022-11-28", "2024-02-29"),
        ("2000-02-29", "2022-11-28"),
        ("1999-12-31", "2099-01-01"),
    ],
)
def test_a_real_date_is_passed_on_unchanged(monkeypatch, older, newer):
    seen = []
    monkeypatch.setattr(compare_module, "run", lambda *given: seen.append(given[:2]) or 0)
    assert cli.main(["compare", older, newer, "--revision", "0" * 40]) == 0
    assert seen == [(older, newer)]


OPENAPI = {"openapi": "3.0.3", "info": {"title": "Things", "version": "1"}}
JSON = "application/json"


def with_info(**changes):
    document = api(thing(a=TEXT))
    document["info"] |= changes
    return document


def with_responses(responses):
    document = api(thing(a=TEXT))
    document["paths"]["/b"] = {"get": {"responses": responses}}
    return document


def with_content(content):
    return with_responses({"200": {"description": "OK", "content": content}})


def with_shared(entries):
    """/b takes its entry from a shared part of the file. /things still has a good answer."""
    document = with_content({JSON: {"$ref": "#/components/x/bad"}})
    return document | {"components": {"x": entries}}


NOWHERE = {"get": {"responses": {"200": {"$ref": "#/components/missing"}}}}


@pytest.mark.parametrize(
    ("document", "said"),
    [
        ([], "not an object"),
        ({}, "does not say that it uses OpenAPI 3"),
        ({"paths": {}}, "does not say that it uses OpenAPI 3"),
        ({"paths": {"/a": NOWHERE}}, "does not say that it uses OpenAPI 3"),
        ({**OPENAPI, "openapi": 3, "paths": {"/a": NOWHERE}}, "does not say"),
        ({**OPENAPI, "openapi": "2.0", "paths": {"/a": NOWHERE}}, "does not say"),
        ({"openapi": "3.0.3", "paths": {"/a": NOWHERE}}, "no title and version"),
        (OPENAPI, "no paths"),
        ({**OPENAPI, "paths": []}, "no paths"),
        ({**OPENAPI, "paths": {}}, "no paths"),
        ({**OPENAPI, "paths": {"a": {}}}, "a is not a path"),
        ({**OPENAPI, "paths": {"/a": None}}, "/a is not a path"),
        ({**OPENAPI, "paths": {"/a": {"get": []}}}, "GET /a has no responses"),
        ({**OPENAPI, "paths": {"/a": {"get": {"summary": "x"}}}}, "GET /a has no responses"),
        ({**OPENAPI, "paths": {"/a": {"get": {}}}}, "GET /a has no responses"),
        ({**OPENAPI, "paths": {"/a": {"get": None}}}, "GET /a has no responses"),
        ({**OPENAPI, "paths": {"/a": {"$ref": "b.json"}}}, "/a only refers to another place"),
        ({**OPENAPI, "paths": {"/a": NOWHERE}}, "KeyError"),
        (with_info(title=7), "no title and version"),
        (with_info(title=" "), "no title and version"),
        (with_info(version=1.1), "no title and version"),
        (with_responses({}), "GET /b has no responses"),
        (with_responses([1]), "GET /b has no responses"),
        (with_responses({"okay": {"description": "x"}}), "a response with the status 'okay'"),
        (with_responses({"200": None}), "no usable response 200"),
        (with_responses({"200": {}}), "a response 200 without a description"),
        (with_responses({"404": {"description": 1}}), "a response 404 without a description"),
        (with_content([]), "content has the wrong type: []"),
        (with_content({JSON: []}), "application/json media entry has the wrong type: []"),
        (with_content({JSON: None}), "application/json media entry has the wrong type: null"),
        (with_content({JSON: "schema"}), "application/json media entry has the wrong type"),
        (
            with_content({"application/JSON": [TEXT]}),
            "application/JSON media entry has the wrong type",
        ),
        (
            with_content({JSON: {"schema": TEXT}, "text/json": 7}),
            "text/json media entry has the wrong type: 7",
        ),
        (with_content({JSON: {"$ref": "#/components/missing"}}), "KeyError"),
        *(
            (with_shared(content), said)
            for content, said in [
                ({"bad": []}, "#/components/x/bad has the wrong type: []"),
                ({"bad": None}, "#/components/x/bad has the wrong type: null"),
                ({"bad": "schema"}, "#/components/x/bad has the wrong type"),
                ({"bad": {"$ref": "#/components/x/next"}, "next": [TEXT]}, "x/next has the wrong"),
                ({"bad": {"$ref": "#/components/x/bad"}}, "only refers to itself"),
                ({"bad": {"$ref": 7}}, "not an OpenAPI file"),
                ({"bad": {"schema": {"$ref": "#/components/x/next"}}, "next": []}, "x/next has"),
            ]
        ),
        (with_content({JSON: {"schema": []}}), "schema has the wrong type: []"),
        (with_content({JSON: {"schema": {"properties": []}}}), "properties has the wrong type"),
        (with_content({JSON: {"schema": {"allOf": {}}}}), "allOf has the wrong type: {}"),
        (with_content({JSON: {"schema": {"items": [TEXT]}}}), "items has the wrong type"),
        (with_content({JSON: {"schema": {"$ref": None}}}), "not an OpenAPI file"),
        (with_content({JSON: []}), "application/json media entry has the wrong type"),
        (with_content({JSON: "text"}), "application/json media entry has the wrong type"),
    ],
)
def test_a_file_that_is_not_openapi_gives_a_sentence_and_saves_nothing(
    monkeypatch, tmp_path, capsys, document, said
):
    """The last ones also hold a good answer for /things, so something could be compared."""
    serve(monkeypatch, {".json": json.dumps(document).encode(), "changelog": b"notes"})
    notes = corpus(tmp_path, hashlib.sha256(b"notes").hexdigest())
    out = tmp_path / "comparison.json"
    assert run("1", "2", "0" * 40, notes, out) == 1
    error = capsys.readouterr().err
    assert "not an OpenAPI file" in error
    assert said in error
    assert not out.exists()


@pytest.mark.parametrize(
    "content",
    [{}, {JSON: {}}, {JSON: {"example": [1]}}, {"text/html": {}, JSON: {"schema": TEXT}}],
    ids=["no content", "an empty entry", "only an example", "beside another kind"],
)
def test_content_without_a_schema_is_fine(monkeypatch, tmp_path, content):
    """OpenAPI does not ask for a schema. Such an answer has no fields to compare."""
    document = json.dumps(with_content(content)).encode()
    serve(monkeypatch, {".json": document, "changelog": b"notes"})
    notes = corpus(tmp_path, hashlib.sha256(b"notes").hexdigest())
    out = tmp_path / "comparison.json"
    assert run("1", "2", "0" * 40, notes, out) == 0
    saved = json.loads(out.read_text())
    assert saved["answers_compared"] == 1 + (JSON in content and "schema" in content[JSON])
    assert saved["removed"] == []


@pytest.mark.parametrize(
    ("entry", "answers"),
    [({"schema": thing(a=TEXT)}, 2), ({"schema": {"$ref": "#/components/x/other"}}, 2), ({}, 1)],
    ids=["a schema", "a shared schema", "no schema"],
)
def test_a_shared_entry_is_read_like_any_other(monkeypatch, tmp_path, entry, answers):
    document = with_shared({"bad": entry, "other": thing(a=TEXT)})
    serve(monkeypatch, {".json": json.dumps(document).encode(), "changelog": b"notes"})
    notes = corpus(tmp_path, hashlib.sha256(b"notes").hexdigest())
    out = tmp_path / "comparison.json"
    assert run("1", "2", "0" * 40, notes, out) == 0
    assert json.loads(out.read_text())["answers_compared"] == answers


def test_two_files_without_a_common_answer_are_not_called_the_same(monkeypatch, tmp_path, capsys):
    older, newer = (json.dumps(api(thing(a=TEXT), route)).encode() for route in ("/a", "/b"))
    serve(monkeypatch, {".1.json": older, ".2.json": newer, "changelog": b"notes"})
    notes = corpus(tmp_path, hashlib.sha256(b"notes").hexdigest())
    assert run("1", "2", "0" * 40, notes, tmp_path / "comparison.json") == 1
    assert "nothing was compared" in capsys.readouterr().err
    assert not (tmp_path / "comparison.json").exists()


def test_a_json_media_object_may_omit_its_schema():
    document = with_content({JSON: {}})
    assert compare_module.not_openapi(document) is None
    assert set(Schemas(document).answers()) == {"GET /things 200"}


def test_a_part_that_someone_added_to_the_paths_is_left_out():
    older, newer = api(thing(a=TEXT)), api(thing())
    older["paths"]["x-note"] = "made by hand"
    older["paths"]["/things"]["get"]["responses"]["x-note"] = "made by hand"
    older["paths"]["/empty"] = {}
    assert compare_module.not_openapi(older) is None
    assert set(removed(older, newer)) == {"a"}


def test_a_download_that_stops_halfway_gives_a_sentence(monkeypatch):
    def urlopen(*_, **__):
        raise IncompleteRead(b"half")

    monkeypatch.setattr(compare_module.urllib.request, "urlopen", urlopen)
    with pytest.raises(ValueError, match="stopped halfway"):
        compare_module.download("https://example.com/file")


WHOLE, CUT = b'{"a": 1}        ', b'{"a": 1}'
STOPPED, UNUSABLE = "stopped halfway .8 of 16 bytes", "no usable size"


@pytest.mark.parametrize(
    ("headers", "sent", "problem"),
    [
        ("Content-Length: 16", WHOLE, None),
        ("Content-Length: 16", CUT, STOPPED),
        ("Content-Length: 16 ", WHOLE, None),
        ("Content-Length: 16 ", CUT, STOPPED),
        ("Content-Length: \t 16 \t ", CUT, STOPPED),
        ("content-length:16", CUT, STOPPED),
        ("Content-Length: 0016", CUT, STOPPED),
        ("Content-Length: 16, 16", CUT, STOPPED),
        ("Content-Length: 16\r\nContent-Length: 16", CUT, STOPPED),
        ("Content-Length: 8\r\nContent-Length: 16", CUT, UNUSABLE),
        ("Content-Length: 8, 16", CUT, UNUSABLE),
        ("Content-Length: +16", CUT, UNUSABLE),
        ("Content-Length: 1_6", CUT, UNUSABLE),
        ("Content-Length: -1", CUT, UNUSABLE),
        ("Content-Length: ", CUT, UNUSABLE),
        ("Content-Length: " + "9" * 5000, CUT, UNUSABLE),
        ("Server: x", CUT, None),
        ("Transfer-Encoding: chunked", b"8\r\n" + CUT + b"\r\n0\r\n\r\n", None),
        ("Transfer-Encoding: chunked", b"8\r\n" + CUT, "stopped halfway"),
    ],
)
def test_a_cut_off_download_is_noticed_even_if_it_is_valid_json(
    monkeypatch, headers, sent, problem
):
    """Python's own HTTP response gives back what came, without an error. If no size is told, only
    broken JSON can show it."""

    class Socket:
        def makefile(self, *_):
            return io.BytesIO(f"HTTP/1.1 200 OK\r\n{headers}\r\n\r\n".encode() + sent)

    def urlopen(url, timeout):
        response = HTTPResponse(Socket())
        response.begin()
        response.url = url
        return response

    monkeypatch.setattr(compare_module.urllib.request, "urlopen", urlopen)
    if problem:
        with pytest.raises(ValueError, match=problem):
            compare_module.download("https://example.com/file")
    else:
        data = compare_module.download("https://example.com/file")[0]
        assert json.loads(data) == {"a": 1}
