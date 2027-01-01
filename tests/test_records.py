import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditor.cli import main
from auditor.records import load_record

ROOT = Path(__file__).parents[1]
EXAMPLES = ROOT / "examples" / "plotroom-483"
RULE = ROOT / "rules" / "github" / "2026-03-10-pull-merge-commit-sha.json"


def changed(path, **changes):
    return json.dumps(json.loads(path.read_text()) | changes)


def test_check_accepts_committed_records(capsys):
    assert main(["check", str(ROOT / "rules"), str(ROOT / "examples")]) == 0
    assert "valid finding plotroom-483-finding" in capsys.readouterr().out


def test_check_rejects_a_bad_file_and_an_empty_directory(tmp_path, capsys):
    assert main(["check", str(tmp_path)]) == 1
    (tmp_path / "bad.json").write_text("{}")
    assert main(["check", str(tmp_path), str(RULE)]) == 1
    assert "bad.json" in capsys.readouterr().err


def test_example_records_link_together():
    rule = load_record(RULE.read_bytes())
    candidate = load_record((EXAMPLES / "candidate.json").read_bytes())
    runs = [load_record(path.read_bytes()) for path in EXAMPLES.glob("run-*.json")]
    finding = load_record((EXAMPLES / "finding.json").read_bytes())
    assert candidate.rule_id == rule.id
    assert {run.candidate_id for run in runs} == {finding.candidate_id} == {candidate.id}
    assert {run.id for run in runs} == set(finding.run_ids)


@pytest.mark.parametrize(
    ("file", "changes"),
    [
        (RULE, {"schema_version": 2}),
        (RULE, {"unexpected": True}),
        # An upgrade needs an explicit target, and a current-version check must not have one.
        (EXAMPLES / "candidate.json", {"scenario": "proposed_upgrade"}),
        (EXAMPLES / "candidate.json", {"target_version": "2026-03-10"}),
        # A replay result means nothing without knowing how many responses changed.
        (EXAMPLES / "run-change.json", {"match_count": None}),
        # Only a human review may call something a bug.
        (EXAMPLES / "finding.json", {"observation": "confirmed_current_bug"}),
        (EXAMPLES / "finding.json", {"run_ids": []}),
    ],
)
def test_invalid_records_are_rejected(file, changes):
    with pytest.raises(ValidationError):
        load_record(changed(file, **changes))
