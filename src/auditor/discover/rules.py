"""Check whether a request and its answer are ones a rule describes."""

import re

from pydantic import JsonValue

from auditor.records import Rule, RuleExample


def matches_route(route: str, path: str) -> bool:
    """Each {name} in a documented route stands for one path segment."""
    pattern = re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(route))
    return re.fullmatch(pattern, path) is not None


def has_field(body: JsonValue, field_path: str) -> bool:
    """Whether the body has the field. [] means every item of a list, so [].x needs x in each."""
    head, _, rest = field_path.partition(".")
    if head == "[]":
        return isinstance(body, list) and bool(body) and all(has_field(i, rest) for i in body)
    if not isinstance(body, dict) or head not in body:
        return False
    return not rest or has_field(body[head], rest)


def applies(rule: Rule, example: RuleExample) -> bool:
    """Whether the rule describes this request and answer. The caller compares the versions."""
    return any(
        match.method == example.method
        and match.status == example.status
        and matches_route(match.route, example.path)
        and has_field(example.body, match.field_path)
        for match in rule.matches
    )
