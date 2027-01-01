"""Check the comparison of search, detector and replay. No network is used."""

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "evaluation/steps/compare.py"


@pytest.fixture(scope="module")
def compare():
    spec = importlib.util.spec_from_file_location("steps_compare", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules["steps_compare"] = module
    spec.loader.exec_module(module)
    yield module
    del sys.modules["steps_compare"]


def test_the_answers_come_from_the_saved_records(compare):
    seen = {}
    for known in compare.PROJECTS:
        _, _, _, tested, findings, runs = compare.saved(known)
        assert len(tested) == len(findings)
        assert len(runs) == 9 * len(findings)
        seen[known.name] = sorted(finding.observation for finding in findings)
    assert seen["Plotroom"] == ["no_regression_observed", "replay_failed"]
    assert seen["Plotroom, fixed"] == ["inconclusive", "inconclusive"]
    assert seen["croft, fixed"] == []


def test_a_test_without_a_replay_stays_open(compare):
    # Counterexample: "no problem seen" for the only candidate leaves nothing.
    done = compare.Row("a", False, candidates=1, answers=["no_regression_observed"])
    assert done.open == 0
    more = compare.Row("b", False, candidates=3, answers=["no_regression_observed"], not_replayed=2)
    assert more.open == 2
    unclear = compare.Row("c", True, candidates=2, answers=["replay_failed", "inconclusive"])
    assert unclear.open == 2


def test_the_summary_counts_kept_projects_and_open_ones(compare):
    rows = [
        compare.Row("a", True, files=2, candidates=1, answers=["replay_failed"]),
        compare.Row("b", False, files=1, candidates=1, answers=["no_regression_observed"]),
    ]
    text = "\n".join(compare.summary(rows))
    assert "| 1. Plain search | 1 of 1 | 1 of 1 | 3 files |" in text
    assert "| 3. Detector and replay | 1 of 1 | 0 of 1 | 1 tests or candidates |" in text


def test_two_tests_of_one_project_are_never_averaged(compare):
    rows = [compare.Row("a", True, replay_seconds=[40.0, 60.0]), compare.Row("b", None)]
    text = "\n".join(compare.replay_times(rows))
    assert "| a | 40.00 and 60.00 | 100.00 |" in text
    assert "| b |" not in text
    assert "The shortest test took 40.00 seconds, the longest 60.00." in text


def test_the_times_on_the_page_are_the_saved_ones(compare):
    page = (SCRIPT.parent / "results.md").read_text("utf-8")
    for known in compare.PROJECTS:
        _, _, _, _, findings, runs = compare.saved(known)
        each = [
            sum(run.duration_seconds for run in runs if run.candidate_id == finding.candidate_id)
            for finding in findings
        ]
        if each:
            shown = " and ".join(f"{seconds:.2f}" for seconds in each)
            assert f"| {known.name} | {shown} | {sum(each):.2f} |" in page
