import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest

from auditor.apifiles.compare import Comparison, field_name
from auditor.apifiles.draft_rule import (
    RuleApproval,
    draft,
    example_body,
    example_path,
    file_name,
    run_approve,
    run_draft,
    text_of,
)
from auditor.discover.detector import load_rules
from auditor.discover.rules import applies
from auditor.evidence.notes import Corpus
from auditor.records import load_record

ROOT = Path(__file__).parents[1]
FOLDER = ROOT / "evaluation/api-files"
NOTES = ROOT / "evaluation/retrieval/notes.json"
COMPARISON = Comparison.model_validate_json((FOLDER / "comparison.json").read_bytes())
CORPUS = Corpus.model_validate_json(NOTES.read_bytes())
BY_HAND = {"2026-03-10-pull-merge-commit-sha.json", "2026-03-10-rate-limit-rate.json"}
DRAFTABLE = [
    item.field for item in COMPARISON.removed if len(item.notes) == 1 and item.notes[0].names_field
]


@pytest.fixture
def work(tmp_path):
    """A copy of the comparison folder, and a rule folder with only the hand-written rules."""
    folder, rules = tmp_path / "api-files", tmp_path / "rules"
    folder.mkdir()
    rules.mkdir()
    shutil.copy(FOLDER / "comparison.json", folder)
    for name in BY_HAND:
        shutil.copy(ROOT / "rules/github" / name, rules)
    return folder, rules


# Real drafts.


def test_fourteen_fields_can_be_drafted():
    assert len(DRAFTABLE) == 14


@pytest.mark.parametrize("field", DRAFTABLE)
def test_every_draft_is_a_valid_rule_whose_examples_fit(field):
    rule = draft(COMPARISON, field, CORPUS.notes)
    assert load_record(text_of(rule)) == rule
    assert applies(rule, rule.positive_example) and applies(rule, rule.near_miss)
    assert rule.near_miss.api_version < rule.api_version == rule.positive_example.api_version


def test_the_rate_draft_matches_the_hand_written_rule():
    by_hand = load_record((ROOT / "rules/github/2026-03-10-rate-limit-rate.json").read_bytes())
    drafted = draft(COMPARISON, "rate", CORPUS.notes)
    assert drafted.matches == by_hand.matches
    assert drafted.citation.source_sha256 == by_hand.citation.source_sha256


def test_the_merge_commit_draft_holds_the_hand_written_matches_and_more():
    by_hand = load_record(
        (ROOT / "rules/github/2026-03-10-pull-merge-commit-sha.json").read_bytes()
    )
    drafted = draft(COMPARISON, "merge_commit_sha", CORPUS.notes)
    assert set(map(str, by_hand.matches)) < set(map(str, drafted.matches))
    assert any("9 endpoints not covered" in limit for limit in drafted.limits)


def test_a_place_under_a_changing_key_is_left_out_and_said():
    rule = draft(COMPARISON, "bundle", CORPUS.notes)
    assert all("*" not in match.field_path for match in rule.matches)
    assert len(rule.matches) == 3
    assert any(limit.startswith("2 endpoints not covered") for limit in rule.limits)


def test_a_field_that_is_still_right_elsewhere_is_said():
    rule = draft(COMPARISON, "assignee", CORPUS.notes)
    assert any("12 answers still have a field called assignee" in line for line in rule.limits)


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("default_branch", "Notes that may fit: 7, 20"),  # Note 7 names it as the replacement.
        ("watchers_count", "Notes that may fit: 20"),  # No note names it.
        ("no_such_field", "no removed field with this name"),
    ],
)
def test_an_unclear_field_is_refused(field, message):
    with pytest.raises(ValueError, match=message):
        draft(COMPARISON, field, CORPUS.notes)


# Small helpers.


def test_example_path_fills_every_placeholder():
    assert example_path("/repos/{owner}/{repo}/pulls/{pull_number}") == "/repos/owner/repo/pulls/1"


def test_example_body_holds_only_the_field():
    assert example_body("items.[].a", 1) == {"items": [{"a": 1}]}
    assert example_body("[].a.b", None) == [{"a": {"b": None}}]


# Approval.


def test_a_draft_is_not_a_rule_until_a_person_approves_it(work):
    folder, rules = work
    assert run_draft(folder, "assignee", NOTES, rules) == 0
    file = folder / "drafts/2026-03-10-assignee.json"
    data = file.read_bytes()
    assert {path.name for path in rules.iterdir()} == BY_HAND

    assert run_approve(folder, "assignee", NOTES, rules, "A person", "said yes in the chat") == 0
    assert (rules / file.name).read_bytes() == data
    assert not file.exists()
    approval = RuleApproval.model_validate_json((folder / "approvals" / file.name).read_bytes())
    assert (approval.reviewer, approval.note) == ("A person", "said yes in the chat")
    assert approval.rule_sha256 == hashlib.sha256(data).hexdigest()


def test_a_changed_draft_is_refused(work, capsys):
    folder, rules = work
    run_draft(folder, "assignee", NOTES, rules)
    file = folder / "drafts/2026-03-10-assignee.json"
    changed = json.loads(file.read_text())
    changed["matches"].pop()
    file.write_text(json.dumps(changed, indent=2) + "\n")
    assert run_approve(folder, "assignee", NOTES, rules, "A person") == 1
    assert "Draft it again" in capsys.readouterr().err
    assert {path.name for path in rules.iterdir()} == BY_HAND
    assert not (folder / "approvals").exists()


def test_approving_without_a_draft_is_refused(work):
    folder, rules = work
    assert run_approve(folder, "assignee", NOTES, rules, "A person") == 1
    assert {path.name for path in rules.iterdir()} == BY_HAND


def test_a_second_rule_for_the_same_field_is_refused(work, capsys):
    folder, rules = work
    assert run_draft(folder, "merge_commit_sha", NOTES, rules) == 1
    assert "already covers this field" in capsys.readouterr().err


def test_a_rule_whose_name_only_looks_different_is_refused(work, capsys):
    folder, rules = work
    data = json.loads((folder / "comparison.json").read_text())
    item = next(item for item in data["removed"] if item["field"] == "has_downloads")
    data["removed"].append({**item, "field": "Has_Downloads"})
    (folder / "comparison.json").write_text(json.dumps(data))
    assert run_draft(folder, "has_downloads", NOTES, rules) == 0
    assert run_approve(folder, "has_downloads", NOTES, rules, "A person") == 0
    used = (rules / "2026-03-10-has-downloads.json").read_bytes()
    assert run_draft(folder, "Has_Downloads", NOTES, rules) == 1
    assert "already exists" in capsys.readouterr().err
    # The same id under another file name is refused too.
    (rules / "2026-03-10-has-downloads.json").rename(rules / "renamed.json")
    assert run_draft(folder, "Has_Downloads", NOTES, rules) == 1
    assert "already uses this id" in capsys.readouterr().err
    assert (rules / "renamed.json").read_bytes() == used


@pytest.mark.parametrize("fails", ["write_bytes", "write_text"])
def test_a_failed_approval_leaves_neither_a_rule_nor_a_record(work, monkeypatch, fails):
    folder, rules = work
    run_draft(folder, "assignee", NOTES, rules)

    def full(self, *args, **kwargs):
        self.touch()
        raise OSError("disk full")

    monkeypatch.setattr(Path, fails, full)
    assert run_approve(folder, "assignee", NOTES, rules, "A person") == 1
    assert {path.name for path in rules.iterdir()} == BY_HAND
    assert list((folder / "approvals").iterdir()) == []
    assert (folder / "drafts/2026-03-10-assignee.json").exists()


def test_a_missing_note_is_said():
    with pytest.raises(ValueError, match="note 24 is not in the notes file"):
        draft(COMPARISON, "assignee", [])


def test_other_notes_than_the_comparison_used_are_refused(work, tmp_path, capsys):
    folder, rules = work
    other = tmp_path / "notes.json"
    other.write_text(CORPUS.model_copy(update={"source_sha256": "0" * 64}).model_dump_json())
    assert run_draft(folder, "assignee", other, rules) == 1
    assert "not the notes that the comparison used" in capsys.readouterr().err


# What is committed.


def test_every_generated_rule_in_use_has_an_approval_for_exactly_that_file():
    for path in (ROOT / "rules/github").glob("*.json"):
        if path.name not in BY_HAND:
            approval = RuleApproval.model_validate_json(
                (FOLDER / "approvals" / path.name).read_bytes()
            )
            assert approval.rule_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
            comparison = (FOLDER / "comparison.json").read_bytes()
            assert approval.comparison_sha256 == hashlib.sha256(comparison).hexdigest()


def test_every_committed_draft_is_what_the_comparison_gives():
    drafts = {file_name(rule): text_of(rule) for rule in map(fresh, DRAFTABLE)}
    for path in (FOLDER / "drafts").glob("*.json"):
        assert path.read_text(encoding="utf-8") == drafts[path.name]


def fresh(field):
    return draft(COMPARISON, field, CORPUS.notes)


def test_the_usage_example_works_with_the_rules_in_use(work):
    """A field that gets a rule later must also leave the usage guide's example."""
    example = re.findall(
        r"auditor (?:draft|approve)-rule (\w+) .*--folder \.\./rule-try --rules \.\./rule-try/rules",
        (ROOT / "docs/usage.md").read_text(encoding="utf-8"),
    )
    assert len(example) == 2 and example[0] == example[1]
    folder, rules = work
    shutil.copytree(ROOT / "rules/github", rules, dirs_exist_ok=True)
    before = {path.name for path in rules.iterdir()}
    assert run_draft(folder, example[0], NOTES, rules) == 0
    assert run_approve(folder, example[0], NOTES, rules, "A person") == 0
    assert len({path.name for path in rules.iterdir()} - before) == 1


def test_the_usage_guide_counts_the_fields_that_can_still_be_drafted():
    rules = load_rules(ROOT / "rules/github")
    covered = {field_name(match.field_path) for rule in rules for match in rule.matches}
    taken = covered & set(DRAFTABLE)
    total, can = len(COMPARISON.removed), len(DRAFTABLE)
    said = (
        f"Of the {total} removed fields, {can} have one. {len(taken)} of these {can} already have "
        f"a rule, so {can - len(taken)} can be drafted today. The other {total - can} would need"
    )
    usage = (ROOT / "docs/usage.md").read_text(encoding="utf-8")
    assert said in usage
    assert all(f"`{field}`" in usage for field in taken)
