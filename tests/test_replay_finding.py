from pathlib import Path

import pytest

from auditor.records import Run, load_record
from auditor.replay.case import Case, HttpAnswer
from auditor.replay.finding import build, observe

CASES = Path(__file__).parents[1] / "cases"
CROFT = Case.model_validate_json((CASES / "croft-release-label/linux.json").read_bytes())


FAILURE = next(step.expect.output for step in CROFT.steps if step.arm == "change")


def run(arm, outcome, attempt=1, matches=1, detail=FAILURE):
    return Run(
        kind="run",
        schema_version=1,
        id=f"c-linux-{arm}-{attempt}",
        candidate_id="c",
        arm=arm,
        attempt=attempt,
        input_digests={"base": "0" * 64},
        match_count=None if arm == "original" else matches,
        outcome=outcome,
        duration_seconds=1.0,
        detail=detail if arm == "change" else None,
    )


def runs(original="passed", control="passed", change="failed", repeat=2):
    arms = {"original": original, "control": control, "change": change}
    return [run(arm, result, n) for arm, result in arms.items() for n in range(1, repeat + 1)]


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (runs(), "replay_failed"),
        (runs(change="passed"), "no_regression_observed"),
        (runs(control="failed"), "inconclusive"),  # The wrapper itself broke the test.
        (runs(original="failed"), "inconclusive"),
        (runs(change="error"), "inconclusive"),
        (runs(change="timeout"), "inconclusive"),
        (runs(change="unsupported"), "unsupported"),
        ([r for r in runs() if r.arm != "control"], "inconclusive"),
        ([], "inconclusive"),
    ],
)
def test_observation(given, expected):
    assert observe(given, FAILURE) == expected


@pytest.mark.parametrize("arm", ["original", "control", "change"])
def test_one_unsupported_attempt_among_passes_is_inconclusive(arm):
    mixed = runs(repeat=3)
    index = next(i for i, r in enumerate(mixed) if (r.arm, r.attempt) == (arm, 2))
    mixed[index] = run(arm, "unsupported", 2)
    assert observe(mixed, FAILURE) == "inconclusive"


def test_an_arm_where_every_attempt_is_unsupported_is_unsupported():
    # original passes 3 of 3, control is unsupported 3 of 3.
    assert observe(runs(control="unsupported", repeat=3), FAILURE) == "unsupported"


def test_attempts_that_disagree_are_inconclusive():
    flaky = runs()
    flaky[-1] = run("change", "passed", 2)
    assert observe(flaky, FAILURE) == "inconclusive"


def test_a_fake_answer_that_was_never_used_is_inconclusive():
    unused = runs()
    unused[-1] = run("change", "failed", 2, matches=0)
    assert observe(unused, FAILURE) == "inconclusive"


def test_arms_that_matched_different_numbers_of_fields_are_inconclusive():
    uneven = [r for r in runs() if r.arm != "change"]
    uneven += [run("change", "failed", n, matches=3) for n in (1, 2)]
    assert observe(uneven, FAILURE) == "inconclusive"


@pytest.mark.parametrize("arm", ["original", "control", "change"])
def test_arms_with_unequal_attempts_are_inconclusive(arm):
    given = [r for r in runs() if (r.arm, r.attempt) != (arm, 2)]
    assert observe(given, FAILURE) == "inconclusive"


def test_a_failure_for_another_reason_is_inconclusive():
    other = runs()
    other[-1] = run("change", "failed", 2, detail="log does not contain the expected text")
    assert observe(other, FAILURE) == "inconclusive"


def test_a_failure_with_no_reviewed_text_is_inconclusive():
    given = [r.model_copy(update={"detail": None}) for r in runs()]
    assert observe(given, None) == "inconclusive"


@pytest.mark.parametrize("change", ["passed", "failed"])
def test_a_refused_new_request_is_inconclusive_whatever_the_test_says(change):
    assert observe(runs(change=change), FAILURE, asked_elsewhere=True) == "inconclusive"
    assert build(CROFT, runs(change=change), 2, asked_elsewhere=True).observation == "inconclusive"


@pytest.mark.parametrize("change", ["passed", "failed"])
def test_an_answer_that_kept_the_field_is_inconclusive_whatever_the_test_says(change):
    assert build(CROFT, runs(change=change), 2, kept=True).observation == "inconclusive"


def test_built_finding_is_a_valid_record_that_claims_no_bug():
    finding = build(CROFT, runs(repeat=3), 3)
    loaded = load_record(finding.model_dump_json())
    assert loaded.observation == "replay_failed"
    assert len(loaded.run_ids) == 9
    assert loaded.review is None
    assert loaded.evidence == []
    assert any("3 times" in limit for limit in loaded.limits)
    assert any("person confirmed" in limit for limit in loaded.limits)


def test_a_different_number_of_uses_is_explained():
    uneven = [r for r in runs(change="passed") if r.arm != "change"]
    uneven += [run("change", "passed", n, matches=3, detail=None) for n in (1, 2)]
    finding = build(CROFT, uneven, 2)
    assert finding.observation == "inconclusive"
    assert any("1 times in the control step and 3 times" in text for text in finding.limits)
    assert not any("control step" in text for text in build(CROFT, runs(), 2).limits)


@pytest.mark.parametrize("arm", ["control", "change"])
@pytest.mark.parametrize("result", ["error", "timeout"])
def test_counts_are_not_compared_when_an_attempt_did_not_finish(arm, result):
    given = runs(change="passed", repeat=3)
    given = [r.model_copy(update={"match_count": 3}) if r.arm == "change" else r for r in given]
    assert any("control step" in text for text in build(CROFT, given, 3).limits)
    given = [run(arm, result, 2) if (r.arm, r.attempt) == (arm, 2) else r for r in given]
    assert not any("control step" in text for text in build(CROFT, given, 3).limits)


def test_a_steady_difference_in_use_is_told_apart_from_one_that_changes():
    def limits(control, change):
        given = [run("original", "passed", n, None) for n in (1, 2)]
        given += [run("control", "passed", n, count) for n, count in enumerate(control, 1)]
        given += [run("change", "passed", n, count) for n, count in enumerate(change, 1)]
        finding = build(CROFT, given, 2)
        assert finding.observation == "inconclusive"
        return " ".join(finding.limits)

    assert "does something different when the field is gone" in limits([118, 118], [122, 122])
    # The same spread in both steps is still a spread, and the report must say why it stopped.
    assert "118 or 119 times in the control step" in limits([118, 119], [118, 119])
    assert "cannot be compared fairly" in limits([118, 119], [118, 119])
    # A step without the field cannot show how the app reacts when the field goes away.
    for control, change in [([1, 1], [0, 0]), ([0, 0], [1, 1]), ([1, 1], [0, 1]), ([0, 1], [1, 1])]:
        said = limits(control, change)
        assert "It was not found in every attempt, so the two steps cannot be compared." in said
        assert "does something different" not in said
        assert "may change from one attempt" not in said


def test_a_report_about_httpx_says_that_other_answers_may_change_too():
    rule = load_record((CASES.parent / "rules/github/2026-03-10-assignee.json").read_bytes())
    http = HttpAnswer(api_version=rule.api_version, matches=rule.matches)
    case = CROFT.model_copy(update={"fake_answer": None, "http_answer": http})
    said = "This step may change any fake answer on the rule's routes"
    assert any(text.startswith(said) for text in build(case, runs(), 2).limits)
    assert not any(text.startswith(said) for text in build(CROFT, runs(), 2).limits)
