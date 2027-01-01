"""Turn one removed field into a draft rule. A person's approval turns the draft into a rule.

A draft lives in its own folder, which no other module reads. Approval checks that the draft is
still what the comparison says, moves it to rules/github/ and records who approved which bytes.
"""

import hashlib
import re
import sys
from datetime import date
from pathlib import Path

from pydantic import JsonValue

from auditor.apifiles.compare import ANY_KEY, Comparison, NoteLink, RemovedField, field_name
from auditor.discover.detector import load_rules
from auditor.evidence.notes import Corpus, Note
from auditor.records import (
    Citation,
    Id,
    Model,
    ResponseMatch,
    Rule,
    RuleExample,
    Sha256,
    Text,
)

CHANGES_PAGE = "https://docs.github.com/en/rest/about-the-rest-api/breaking-changes"


class RuleApproval(Model):
    """A person's yes to one exact rule file."""

    rule_id: Id
    reviewer: Text
    approved: date
    note: Text | None
    """How the permission was given, when the person did not run the command themselves."""
    rule_sha256: Sha256
    comparison_sha256: Sha256


def text_of(rule: Rule) -> str:
    return rule.model_dump_json(indent=2) + "\n"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rule_id(field: str, version: str) -> str:
    return f"github-{version}-{field.lower().replace('_', '-')}"


def file_name(rule: Rule) -> str:
    return f"{rule.id.removeprefix('github-')}.json"


def the_note(removed: RemovedField) -> NoteLink:
    """The one note that explains the removal. When that is not clear, a person must decide."""
    if len(removed.notes) != 1 or not removed.notes[0].names_field:
        numbers = ", ".join(str(note.number) for note in removed.notes) or "none"
        raise ValueError(
            f"{removed.field}: a draft needs exactly one note, and it must name the field. "
            f"Notes that may fit: {numbers}. Write this rule by hand"
        )
    return removed.notes[0]


def example_path(route: str) -> str:
    """A path that fits the route: /repos/{owner}/{repo}/pulls/{pull_number} gives .../pulls/1."""
    return re.sub(r"\{(\w+)\}", lambda m: "1" if m[1].endswith(("number", "id")) else m[1], route)


def example_body(field_path: str, value: JsonValue) -> JsonValue:
    """The smallest answer that has the field."""
    for part in reversed(field_path.split(".")):
        value = [value] if part == "[]" else {part: value}
    return value


def count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def limits(comparison: Comparison, removed: RemovedField, link: NoteLink) -> list[str]:
    """What the rule does not cover, in short. The comparison file has every endpoint."""
    versions = f"{comparison.older.api_version} and {comparison.newer.api_version}"
    found = [
        (
            f"Endpoints and field paths come from comparing GitHub's API files for {versions}. "
            "The exact files and all differences are in evaluation/api-files/comparison.json."
        ),
        f"Covers answers only, not requests that send {removed.field}, and no webhook messages.",
        "No real project was used to write this rule. Both examples are made up.",
    ]
    if extra := len(link.files_only):
        found.append(
            f"{count(extra, 'endpoint')} covered here: only the API files show the removal, "
            "and GitHub's change note does not list it."
        )
    for reason in sorted({item.reason for item in link.notes_only}):
        missing = sum(item.reason == reason for item in link.notes_only)
        found.append(
            f"{count(missing, 'endpoint')} not covered: GitHub's change note lists it, but {reason}."
        )
    changing = [path for path in removed.paths if ANY_KEY in path.split(".")]
    if answers := {answer for path in changing for answer in removed.paths[path]}:
        found.append(
            f"{count(len(answers), 'endpoint')} not covered: the field sits under a key that "
            "changes, and a rule cannot describe that yet."
        )
    if kept := len(removed.still_there):
        found.append(
            f"{count(kept, 'answer')} still have a field called {removed.field} in another "
            "place. A fake with it there is right."
        )
    return found


def draft(comparison: Comparison, field: str, notes: list[Note]) -> Rule:
    """The rule for one removed field. The same comparison always gives the same rule."""
    removed = next((item for item in comparison.removed if item.field == field), None)
    if removed is None:
        raise ValueError(f"{field}: the comparison has no removed field with this name")
    link = the_note(removed)
    title = next((note.title for note in notes if note.number == link.number), None)
    if title is None:
        raise ValueError(f"{field}: note {link.number} is not in the notes file")
    matches = []
    for path, answers in removed.paths.items():
        if ANY_KEY in path.split("."):
            continue
        for answer in answers:
            method, route, status = answer.split(" ")
            matches.append(
                ResponseMatch(method=method, route=route, status=int(status), field_path=path)
            )
    if not matches:
        raise ValueError(f"{field}: no removed path can be written as a rule")
    matches.sort(key=lambda match: (match.route, match.method, match.status, match.field_path))
    # The simplest place makes the clearest example.
    simple = min(matches, key=lambda m: (m.field_path.count("."), m.method != "GET", len(m.route)))
    endpoints = len({(match.method, match.route) for match in matches})

    def example(description: str, version: str) -> RuleExample:
        return RuleExample(
            description=f"Made-up example, not taken from a real project. {description}",
            method=simple.method,
            path=example_path(simple.route),
            api_version=version,
            status=simple.status,
            body=example_body(simple.field_path, removed.sample),
        )

    return Rule(
        kind="rule",
        schema_version=1,
        id=rule_id(field, comparison.newer.api_version),
        provider="github",
        api_version=comparison.newer.api_version,
        change="response_field_removed",
        summary=(
            f"{field} is removed from the answers of {count(endpoints, 'endpoint')}. "
            f"GitHub's note {link.number}: {title.rstrip('.')}."
        ),
        matches=matches,
        citation=Citation(
            url=CHANGES_PAGE,
            source_url=comparison.notes_url,
            source_sha256=comparison.notes_sha256,
            retrieved=comparison.compared,
        ),
        positive_example=example(
            "A mock for the new version still returns the removed field.",
            comparison.newer.api_version,
        ),
        near_miss=example(
            "Same response, but the client requests the older version that still has the field.",
            comparison.older.api_version,
        ),
        limits=limits(comparison, removed, link),
    )


def refuse_second_rule(rules_folder: Path, rule: Rule, field: str) -> None:
    if (rules_folder / file_name(rule)).exists():
        raise ValueError(f"{rules_folder / file_name(rule)}: already exists")
    for known in load_rules(rules_folder):
        if known.id == rule.id:
            raise ValueError(f"{field}: {known.id} already uses this id")
        names = {field_name(match.field_path) for match in known.matches}
        if known.api_version == rule.api_version and field in names:
            raise ValueError(f"{field}: {known.id} already covers this field")


def prepare(folder: Path, field: str, notes_file: Path, rules_folder: Path) -> tuple[Rule, bytes]:
    """The draft that the saved comparison gives today, and the comparison's bytes."""
    data = (folder / "comparison.json").read_bytes()
    comparison = Comparison.model_validate_json(data)
    corpus = Corpus.model_validate_json(notes_file.read_bytes())
    if corpus.source_sha256 != comparison.notes_sha256:
        raise ValueError(f"{notes_file}: not the notes that the comparison used")
    rule = draft(comparison, field, corpus.notes)
    refuse_second_rule(rules_folder, rule, field)
    return rule, data


def run_draft(folder: Path, field: str, notes_file: Path, rules_folder: Path) -> int:
    """The draft-rule command."""
    try:
        rule, _ = prepare(folder, field, notes_file, rules_folder)
        file = folder / "drafts" / file_name(rule)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text_of(rule), encoding="utf-8")
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(rule.summary)
    print(f"{file}: a draft. It is not used until a person approves it")
    return 0


def run_approve(
    folder: Path,
    field: str,
    notes_file: Path,
    rules_folder: Path,
    reviewer: str,
    note: str | None = None,
) -> int:
    """The approve-rule command: move an unchanged draft into the rules and record who said yes."""
    try:
        rule, comparison = prepare(folder, field, notes_file, rules_folder)
        drafted = folder / "drafts" / file_name(rule)
        data = drafted.read_bytes()
        if data != text_of(rule).encode():
            raise ValueError(f"{drafted}: not what the comparison gives. Draft it again")
        approval = RuleApproval(
            rule_id=rule.id,
            reviewer=reviewer,
            approved=date.today(),
            note=note,
            rule_sha256=sha256(data),
            comparison_sha256=sha256(comparison),
        )
        record = folder / "approvals" / file_name(rule)
        record.parent.mkdir(parents=True, exist_ok=True)
        used = rules_folder / file_name(rule)
        try:
            used.write_bytes(data)
            record.write_text(approval.model_dump_json(indent=2) + "\n", encoding="utf-8")
        except OSError:
            # Never leave a rule without its approval, or an approval without its rule.
            used.unlink(missing_ok=True)
            record.unlink(missing_ok=True)
            raise
        drafted.unlink()
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"{reviewer} approved {rule.id}. Discovery and audits use it from now on")
    return 0
