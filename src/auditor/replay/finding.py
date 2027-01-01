"""Turn the runs of one case into a Finding. It reports what the runs show, never a bug."""

from auditor.records import Finding, Run
from auditor.replay.case import Case, HttpAnswer

ARMS = ("original", "control", "change")


def observe(
    runs: list[Run],
    failure_text: str | None,
    asked_elsewhere: bool = False,
    kept: bool = False,
) -> str:
    """Work out the observation from the runs, never from an explanation of them.

    failure_text is the reviewed text that the change arm must fail with. The runner puts it in
    a run's detail only when that run met every expectation.

    asked_elsewhere says that the fake refused a request which the app made only without the field.
    Then neither a pass nor a failure says how the app does without it, also when
    the app caught the error and the test passed.

    kept says that the app got an answer on the rule's route which the tool could not change, such
    as a stream, one with another copy of the field, or one from another host or without a clear
    version. The field may still be in it, so the test did not run fully without the field.

    Attempts within an arm must agree first. Mixed outcomes, such as passed and unsupported,
    give "inconclusive". An arm whose attempts were all unsupported gives "unsupported".

    Any other doubt gives "inconclusive": an error, a missing arm, arms with unequal attempts,
    a fake answer that was never used or was used a different number of times in the two replay
    arms, a control that did not pass, or a failure for another reason.
    """
    by_arm = {arm: [run for run in runs if run.arm == arm] for arm in ARMS}
    results = {arm: {run.outcome for run in arm_runs} for arm, arm_runs in by_arm.items()}
    if any(len(seen) > 1 for seen in results.values()):
        return "inconclusive"
    if {"unsupported"} in results.values():
        return "unsupported"
    if not all(by_arm.values()):
        return "inconclusive"
    if len({len(arm_runs) for arm_runs in by_arm.values()}) > 1:
        return "inconclusive"
    if any(seen & {"error", "timeout"} for seen in results.values()):
        return "inconclusive"
    match_counts = {run.match_count for run in by_arm["control"] + by_arm["change"]}
    if len(match_counts) > 1 or 0 in match_counts:
        return "inconclusive"
    if results["original"] != {"passed"} or results["control"] != {"passed"}:
        return "inconclusive"
    if asked_elsewhere or kept:
        return "inconclusive"
    if results["change"] == {"passed"}:
        return "no_regression_observed"
    explained = failure_text and all(run.detail == failure_text for run in by_arm["change"])
    return "replay_failed" if explained else "inconclusive"


def build(
    case: Case,
    runs: list[Run],
    repeat: int,
    asked_elsewhere: bool = False,
    kept: bool = False,
) -> Finding:
    change = next((step for step in case.steps if step.arm == "change"), None)
    expected = change.expect if change else None
    failure_text = expected.output if expected else case.reviewed_failure
    limits = [
        "Computed from the runs alone. It is not a claim that the project has a bug.",
        f"Each arm ran {repeat} time{'s' if repeat > 1 else ''}.",
    ]
    counts = {
        arm: sorted({run.match_count for run in runs if run.arm == arm} - {None})
        for arm in ("control", "change")
    }
    # An attempt that did not finish may have stopped counting halfway.
    finished = all(run.outcome in ("passed", "failed") for run in runs if run.arm in counts)
    if (
        finished
        and all(counts.values())
        and len({count for seen in counts.values() for count in seen}) > 1
    ):
        with_field, without = (" or ".join(map(str, counts[arm])) for arm in counts)
        if any(0 in seen for seen in counts.values()):
            # Without the field in both steps, nothing shows how the app reacts when it goes away.
            why = "It was not found in every attempt, so the two steps cannot be compared."
        elif repeat > 1 and all(len(seen) == 1 for seen in counts.values()):
            why = (
                "Every attempt gave the same numbers, so the app does something different when "
                "the field is gone. This test does not check whether that matters."
            )
        else:
            why = (
                "The numbers may change from one attempt to the next, so the two steps cannot be "
                "compared fairly."
            )
        limits.append(
            f"The field was found {with_field} times in the control step and {without} times in "
            f"the step that takes it out. {why}"
        )
    if case.fake_answer:
        limits.append(
            "The wrapper cannot see the request. A person confirmed the version and route "
            "from the code."
        )
        limits.append(
            "The wrapper counts how often the fake answer was built, not whether the app used it. "
            "It also cannot tell whether the app then looked for the value somewhere else. If it "
            "did, a failure may come from this fake answer and not from the app."
        )
    if case.http_answer:
        limits.append(
            "This step may change any fake answer on the rule's routes, not only the one that this "
            "report names. That one was linked to the test by reading the code."
        )
    if case.http_answer and case.http_answer.host != HttpAnswer.model_fields["host"].default:
        limits.append(
            f"This test uses a made-up address, {case.http_answer.host}. The approved draft says "
            "that it stands for GitHub's API."
        )
    return Finding(
        kind="finding",
        schema_version=1,
        id=f"{case.candidate_id}-linux-finding",
        candidate_id=case.candidate_id,
        run_ids=[run.id for run in runs],
        observation=observe(runs, failure_text, asked_elsewhere, kept),
        # Filled later by the evidence module, which explains a finding but never decides it.
        evidence=[],
        limits=limits,
        review=None,
    )
