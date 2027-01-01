from pathlib import Path

import pytest

from auditor.discover.rules import applies, has_field, matches_route
from auditor.records import Rule, load_record

RULES = sorted((Path(__file__).parents[1] / "rules" / "github").glob("*.json"))


def without_field(body, field_path):
    """A copy of the body with only that field removed. [] means every item of a list."""
    head, _, rest = field_path.partition(".")
    if head == "[]" and isinstance(body, list):
        return [without_field(item, rest) for item in body]
    if not isinstance(body, dict) or head not in body:
        return body
    if rest:
        return {**body, head: without_field(body[head], rest)}
    return {key: value for key, value in body.items() if key != head}


@pytest.fixture(params=RULES, ids=[path.stem for path in RULES])
def rule(request) -> Rule:
    loaded = load_record(request.param.read_bytes())
    assert isinstance(loaded, Rule)
    assert loaded.id == f"github-{request.param.stem}"
    return loaded


def test_every_rule_file_is_checked():
    assert {"2026-03-10-pull-merge-commit-sha", "2026-03-10-rate-limit-rate"} <= {
        path.stem for path in RULES
    }


def test_file_name_starts_with_the_rule_version(rule):
    # The fixture has already checked that the id is the file name.
    assert rule.id.startswith(f"github-{rule.api_version}-")


def test_positive_example_uses_the_new_version_and_still_has_the_field(rule):
    assert rule.positive_example.api_version == rule.api_version
    assert applies(rule, rule.positive_example)


def test_near_miss_has_the_field_but_an_older_version(rule):
    # Dates in the same YYYY-MM-DD format compare correctly as text.
    assert rule.near_miss.api_version < rule.api_version
    assert applies(rule, rule.near_miss)


def test_an_example_without_the_field_does_not_apply(rule):
    example = rule.positive_example
    body = example.body
    for match in rule.matches:
        body = without_field(body, match.field_path)
    assert not applies(rule, example.model_copy(update={"body": body}))


@pytest.mark.parametrize(
    ("body", "field_path", "expected"),
    [
        ({"x": 1, "y": 2}, "x", {"y": 2}),
        ([{"x": 1, "y": 2}, {"x": 3}], "[].x", [{"y": 2}, {}]),
        ({"a": {"b": 1, "c": 2}}, "a.b", {"a": {"c": 2}}),  # The rest of the parent stays.
        ({"x": 1}, "[].x", {"x": 1}),  # A match for another shape of answer changes nothing.
    ],
)
def test_removing_a_field_leaves_the_rest(body, field_path, expected):
    assert without_field(body, field_path) == expected
    assert not has_field(expected, field_path)


@pytest.mark.parametrize(
    ("route", "path", "expected"),
    [
        ("/rate_limit", "/rate_limit", True),
        ("/rate_limit", "/rate_limit/core", False),
        ("/repos/{owner}/{repo}/pulls/{pull_number}", "/repos/a/b/pulls/4", True),
        ("/repos/{owner}/{repo}/pulls/{pull_number}", "/repos/a/b/pulls", False),
        ("/repos/{owner}/{repo}/pulls/{pull_number}", "/repos/a/b/c/pulls/4", False),
    ],
)
def test_route_matching(route, path, expected):
    assert matches_route(route, path) is expected


@pytest.mark.parametrize(
    ("body", "field_path", "expected"),
    [
        ({"rate": {}}, "rate", True),
        ({"resources": {"rate": {}}}, "rate", False),  # Only the root key counts.
        ([{"merge_commit_sha": "a"}, {"merge_commit_sha": "b"}], "[].merge_commit_sha", True),
        ([{"merge_commit_sha": "a"}, {}], "[].merge_commit_sha", False),
        ([], "[].merge_commit_sha", False),
        ({"a": {"b": 1}}, "a.b", True),
    ],
)
def test_field_lookup(body, field_path, expected):
    assert has_field(body, field_path) is expected
