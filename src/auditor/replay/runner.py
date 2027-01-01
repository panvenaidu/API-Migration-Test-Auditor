"""Run every step of a case and compare each one with its expected result."""

import difflib
import json
import re
import tempfile
from pathlib import Path

from auditor.records import Run
from auditor.replay import case as cases
from auditor.replay import container, fake_answer, finding
from auditor.replay.case import Case, Step
from auditor.replay.container import Execution
from auditor.terminal import printable

PLUGIN_MODE = {"control": "control", "change": "omit"}
WRAPPER = Path(__file__).with_name("auditor_wrap.py")
LOAD_WRAPPER = ["-p", "auditor_wrap"]
"""Loads the wrapper before any test, because a test may empty the environment that it reads."""
HTTP_PLUGIN = Path(__file__).with_name("http_answers.py")
SUMMARY = re.compile(
    r"^(?:=+ )?(\d+ (?:subtests )?\w+(?:, \d+ (?:subtests )?\w+)*) in [\d.]+s", re.MULTILINE
)
MATCH = re.compile(r"^(?:control|omit) \S+ /\S* \S+$", re.MULTILINE)
HELPERS = {"auditor_wrap.py": WRAPPER, "auditor_http_answers.py": HTTP_PLUGIN}
"""Our files that change a fake answer, by their names in a run's digests."""
REQUEST = re.compile(r"^request (\S+) (/.*?) (\d{1,9}|error)(?: ([0-9a-f]{16}))?$", re.MULTILINE)
"""Method, path, status and the digest of the whole request. A path may hold spaces."""
OTHER = re.compile(r"^(?:other|unclear) (host|version) ([\w.:-]{1,253})$", re.MULTILINE)
"""The HTTPX plugin saw the field on the right route, but from another host or API version."""

UNCLEAR = re.compile(r"^unclear version (\S+)$", re.MULTILINE)
"""A version that is not clearly older than the rule's one, such as a missing header."""

KEPT = re.compile(r"^unread (\S+ /.*)$", re.MULTILINE)
"""The HTTPX plugin gave the test an answer as it was, and could not rule out the field in it."""


NOT_CHANGED = (
    "The tool could not take every copy of the field out of this fake answer, so it may still be "
    "in it: "
)
ELSEWHERE = "The app also got the field from another host: "
NO_VERSION = "The app also got the field without asking for a clearly older API version. It sent: "
REFUSED = "Without the field the app asked for something else, and the fake answer refused: "
ABORTED = re.compile(r"^!+ (?:_pytest\.outcomes\.Exit|KeyboardInterrupt)\b", re.MULTILINE)
"""pytest writes this when something stopped it. A test can stop it with any exit status, also 0."""
STOPPED_ITSELF = re.compile(r"!+ .* !+")
"""The line before the last one, if pytest stopped after an error because of -x or --maxfail."""
AT_SETUP = re.compile(r"^_+ ERROR at setup of ", re.MULTILINE)
UNREAD = "The test failed. No person has accepted the reason yet."
"""Recorded when a drafted case fails for the first time. It keeps the finding inconclusive."""


def counts(output: str) -> dict[str, int]:
    """Read test results from pytest's last summary line, such as '1 failed, 2 passed in 0.43s'.

    Warnings are left out because they are not test results. So are subtests that passed: pytest
    counts them apart, as in '1 passed, 2 subtests passed', and the test itself is counted too. A
    subtest that failed counts as a failure, as pytest does. Any other one stays in as a doubt.
    """
    found = SUMMARY.findall(output)
    if not found:
        return {}
    pairs = [part.split(" ", 1) for part in found[-1].split(", ")]
    # A test can print such a line itself. Python refuses to read a number with 4,301 digits.
    if any(len(number) > 9 for number, _ in pairs):
        return {}
    seen = {word.removesuffix("s"): int(number) for number, word in pairs}
    seen.pop("warning", None)
    seen.pop("subtests passed", None)
    return seen


def interrupted(execution: Execution) -> bool:
    """Whether pytest stopped before it was done. It still counts the tests that came before, so its
    last line looks like a result. Status 2 is pytest's own word for this. With another status, the
    reason stands after the last line."""
    ends = [found.end() for found in SUMMARY.finditer(execution.output)]
    return execution.exit_status == 2 or bool(
        ends and ABORTED.search(execution.output, pos=ends[-1])
    )


def stopped_itself(step: Step, execution: Execution) -> bool:
    """Whether pytest left cases out with exit status 1 and no failed test that explains it. After a
    failure the test gave its answer. In the step without the field, an error is an answer too."""
    seen = counts(execution.output)
    if execution.exit_status != 1 or not seen:
        return False
    if any(word.endswith("failed") for word in seen):
        return False
    if "error" not in seen:
        return True
    last = [found.start() for found in SUMMARY.finditer(execution.output)][-1]
    before = execution.output[:last].splitlines()[-1:]
    return step.arm != "change" and any(map(STOPPED_ITSELF.fullmatch, before))


def outcome(execution: Execution) -> str:
    if execution.exit_status is None:
        return "timeout"
    if not execution.complete or interrupted(execution):
        return "error"
    seen = counts(execution.output)
    if execution.exit_status == 0 and set(seen) == {"passed"}:
        return "passed"
    # The plugin reports "no matching field" as an error, so it never counts as a failure.
    # Neither does a run where something was skipped too, because that part shows nothing.
    if execution.exit_status == 1 and "failed" in seen and set(seen) <= {"failed", "passed"}:
        return "failed"
    return "error"


def unfinished(step: Step, execution: Execution) -> str | None:
    """Why an attempt says nothing about the test, or None when pytest came to an end and told what
    it saw. A skipped or broken test is such an end, too. A stopped container or a stopped pytest is
    not one.
    """
    if execution.exit_status is None:
        return "it reached the time limit"
    if execution.exit_status == container.STOPPED:
        return "it printed too much and was stopped"
    seen, status = counts(execution.output), f"(exit status {execution.exit_status})"
    if step.arm == "original" and (set(seen) == {"error"} or AT_SETUP.search(execution.output)):
        # Nothing of ours is in this step, so its surroundings are broken. An error after the test
        # is another thing: then the test ran and gave its answer.
        return "pytest could not start the unchanged test"
    if execution.exit_status in (2, 4) and set(seen) == {"error"}:
        return f"pytest could not load the test file {status}"
    if step.arm == "control" and (set(seen) == {"error"} or AT_SETUP.search(execution.output)):
        # The field is still there in this step, so its absence cannot be the reason. In the step
        # without the field it can, because the setup itself may need the field.
        return "pytest could not start the test, although the field was still there"
    if interrupted(execution) or stopped_itself(step, execution):
        return f"something stopped pytest before it was done {status}"
    if execution.exit_status not in (0, 1) or not seen:
        return f"it ended without a result of the test {status}"
    return None


def problems(step: Step, execution: Execution) -> list[str]:
    """Explain every way a step differs from what the case expects."""
    expect = step.expect
    if expect is None:
        return []
    found = []
    wanted = "failed" if expect.failed else "passed"
    if (actual := outcome(execution)) != wanted:
        found.append(f"expected {wanted}, got {actual}")
    if not execution.complete:
        return found
    seen = counts(execution.output)
    want = {k: v for k, v in (("passed", expect.passed), ("failed", expect.failed)) if v}
    if seen != want:
        found.append(f"expected counts {want}, got {seen}")
    matches = len(MATCH.findall(execution.output))
    if matches != (expect.matches or 0):
        found.append(f"expected {expect.matches or 0} matched fields, got {matches}")
    if expect.output and expect.output not in execution.output:
        found.append(f"log does not contain {expect.output!r}")
    return found


def refused(execution: Execution, control: list[Execution]) -> list[str]:
    """Requests that only the change arm made and that the fake turned down.

    The app then looked for the value somewhere else, and this test cannot show whether that
    works. Only the HTTPX plugin logs requests, so for a dictionary this finds nothing.
    A test that was stopped early gives no full list, so then there is nothing to compare.
    """
    if not all(run.complete for run in [execution, *control]):
        return []
    before = {found for run in control for found in REQUEST.findall(run.output)}
    new = [found for found in REQUEST.findall(execution.output) if found not in before]
    return list(
        dict.fromkeys(
            f"{method} {path} ({status})"
            for method, path, status, _ in new
            if status == "error" or int(status) >= 400
        )
    )


def explain(case: Case, step: Step, execution: Execution, control: list[Execution]) -> str | None:
    """Say why a step with no expected result ended as it did, in reviewed or fixed words only."""
    if execution.exit_status == container.STOPPED:
        return "The test printed too much, so it was stopped."
    result = outcome(execution)
    if result == "passed":
        if step.arm in PLUGIN_MODE and not MATCH.search(execution.output):
            others = dict.fromkeys(OTHER.findall(execution.output))
            seen = "".join(f" It did on the right route, but with {n} {v}." for n, v in others)
            return "The test never used a fake answer with the removed field." + seen
        return None
    if result != "failed":
        return f"The test gave no usable result ({result})."
    if step.arm != "change":
        return "The test already fails while the field is still there."
    if (failed := counts(execution.output)["failed"]) != 1:
        return f"{failed} tests or subtests failed. The tool reads failures one at a time."
    text = case.reviewed_failure
    if text and text in execution.output and not any(text in run.output for run in control):
        return text
    if text:
        return "The test failed, but not for the reason a person accepted."
    return UNREAD


def replay(
    case_file: Path,
    out: Path,
    repeat: int = 1,
    saved: dict[str, Path] | None = None,
    whole: bool = False,
) -> bool:
    """Run each step of a case repeat times, write logs, Run records and a Finding to out,
    and say whether every attempt matched. Results of an earlier replay in out are removed.
    saved holds archives that are already on disk. Their digests are checked like any download.
    whole stops at the first attempt that did not come to an end, and raises RuntimeError. It is for
    a caller that has an earlier result, which such a replay must not replace.
    """
    if repeat < 1:
        raise ValueError("repeat must be at least 1")
    case = Case.model_validate_json(case_file.read_bytes())
    out.mkdir(parents=True, exist_ok=True)
    clear_results(case, out)
    with tempfile.TemporaryDirectory(prefix="auditor-") as scratch:
        root = Path(scratch)
        sources = {
            name: cases.fetch(name, src, root, (saved or {}).get(name))
            for name, src in case.sources.items()
        }
        pinned = root / "requirements.txt"
        if case.lockfile_from:
            lockfile = sources[case.lockfile_from] / "uv.lock"
            pinned.write_text(cases.requirements(lockfile, case.skip_packages), encoding="utf-8")
        else:
            pinned.write_bytes((case_file.resolve().parents[1] / case.requirements).read_bytes())
        deps = root / "deps"
        cases.install(pinned, case.python_version, deps)
        container.pull(case.image)

        matched = True
        runs: list[Run] = []
        control: list[Execution] = []
        asked_elsewhere = kept = False
        for step in case.steps:
            mounts = {**layout(case, step, sources), "/deps": deps}
            command = ["python", "-B", "-m", "pytest", "-p", "no:cacheprovider"]
            command += ["-qs", "--tb=short"]
            for name in case.pytest_plugins:
                command += ["-p", name]
            env = {"PYTHONPATH": "/plugin:/app:/deps", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
            changed = {}
            if step.arm in PLUGIN_MODE and case.fake_answer:
                changed = wrap_answer(case, step, sources, root / step.name, out)
                mounts |= changed
                command += LOAD_WRAPPER
                env |= {
                    "AUDITOR_MODE": PLUGIN_MODE[step.arm],
                    "AUDITOR_FIELD": case.fake_answer.field,
                    "AUDITOR_VERSION": case.fake_answer.api_version,
                    "AUDITOR_ROUTE": case.fake_answer.route,
                }
            elif step.arm in PLUGIN_MODE and case.http_answer:
                changed = {"/plugin/auditor_http_answers.py": HTTP_PLUGIN}
                mounts |= changed
                command += ["-p", "auditor_http_answers"]
                env |= {
                    "AUDITOR_MODE": PLUGIN_MODE[step.arm],
                    "AUDITOR_HTTP": json.dumps(case.http_answer.model_dump(mode="json")),
                }
            elif step.arm in PLUGIN_MODE:
                changed = {"/plugin/replay.py": case_file.with_name("replay.py")}
                mounts |= changed
                command += ["-p", "replay", "--replay", PLUGIN_MODE[step.arm]]
            digests = {name: case.sources[name].sha256 for name in {step.app, step.tests}}
            digests |= {
                "image": case.image.rpartition(":")[2],
                "requirements.txt": cases.sha256(pinned),
            }
            digests |= {Path(name).name: cases.sha256(file) for name, file in changed.items()}
            # Every attempt uses this same image, mounts and limits, so one check covers them.
            container.check_isolation(case.image, mounts)
            for attempt in range(1, repeat + 1):
                execution = container.run(case.image, [*command, step.test_id], mounts, env)
                (out / f"{step.name}-{attempt}.log").write_text(execution.output, encoding="utf-8")
                if whole and (why := unfinished(step, execution)):
                    raise RuntimeError(
                        "the new replay gave no usable comparison. "
                        f"{step.name} attempt {attempt} says nothing, because {why}."
                    )
                found = problems(step, execution)
                if step.arm == "control":
                    control.append(execution)
                if step.arm == "change" and (requests := refused(execution, control)):
                    asked_elsewhere = True
                    found.append(REFUSED + ", ".join(requests))
                if answers := dict.fromkeys(KEPT.findall(execution.output)):
                    kept = True
                    found.append(NOT_CHANGED + ", ".join(answers))
                hosts = [name for kind, name in OTHER.findall(execution.output) if kind == "host"]
                versions = UNCLEAR.findall(execution.output)
                for text, names in ((ELSEWHERE, hosts), (NO_VERSION, versions)):
                    # Without any match, explain() says it. That is no doubt but a wrong draft.
                    if names and MATCH.search(execution.output):
                        kept = True
                        found.append(text + ", ".join(dict.fromkeys(names)))
                matched = matched and not found
                detail = "; ".join(found) or (
                    step.expect.output if step.expect else explain(case, step, execution, control)
                )
                note = "; ".join(found) or ("as expected" if step.expect else detail or "finished")
                result = f"{outcome(execution)}, {note}"
                # Both lines can hold what the test printed, so nothing in them may steer a terminal.
                print(f"{step.name} attempt {attempt}: {printable(result)}")
                if found:
                    print(printable(execution.output))
                if step.arm:
                    record = to_record(case, step, execution, digests, detail, attempt)
                    runs.append(record)
                    file = out / f"run-{step.arm}-{attempt}.json"
                    file.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        result = finding.build(case, runs, repeat, asked_elsewhere, kept)
        text = result.model_dump_json(indent=2) + "\n"
        (out / "finding.json").write_text(text, encoding="utf-8")
        print(f"finding: {result.observation}")
    return matched


def clear_results(case: Case, out: Path) -> None:
    """Remove files that replaying this case writes, so old attempts never mix with new ones.

    Anything else in the folder stays, and so does any folder, even one with a matching name.
    """
    steps = "|".join(re.escape(step.name) for step in case.steps)
    ours = re.compile(
        rf"finding\.json|wrapped\.diff|run-(?:original|control|change)-\d+\.json|(?:{steps})-\d+\.log"
    )
    for file in out.iterdir():
        if not file.is_dir() and ours.fullmatch(file.name):
            file.unlink()


def layout(case: Case, step: Step, sources: dict[str, Path]) -> dict[str, Path]:
    """Mount the application and the tests, which may come from different versions."""
    app, tests = sources[step.app], sources[step.tests]
    if case.layout == "src":
        return {"/work": tests, "/app": app / case.app_folder}
    mounts = {"/work": app}
    if step.tests != step.app:
        mounts[f"/work/{step.test_file}"] = tests / step.test_file
    return mounts


def wrap_answer(
    case: Case, step: Step, sources: dict[str, Path], folder: Path, out: Path
) -> dict[str, Path]:
    """Write a copy of the file with its fake answer wrapped, and keep the difference."""
    name = case.fake_answer.file or step.test_file
    # The detector reads files with a byte order mark too, but Python cannot parse the mark itself.
    original = (sources[step.tests] / name).read_text(encoding="utf-8-sig")
    wrapped = fake_answer.wrap(original, case.fake_answer.line, case.fake_answer.field)
    folder.mkdir()
    file = folder / "test.py"
    file.write_text(wrapped, encoding="utf-8")
    lines = [text.splitlines(keepends=True) for text in (original, wrapped)]
    difference = difflib.unified_diff(*lines, name, "wrapped", n=0)
    (out / "wrapped.diff").write_text("".join(difference), encoding="utf-8")
    return {f"/work/{name}": file, "/plugin/auditor_wrap.py": WRAPPER}


def to_record(
    case: Case,
    step: Step,
    execution: Execution,
    digests: dict[str, str],
    detail: str | None,
    attempt: int = 1,
) -> Run:
    counted = step.arm in PLUGIN_MODE and execution.complete
    return Run(
        kind="run",
        schema_version=1,
        id=f"{case.candidate_id}-linux-{step.arm}-{attempt}",
        candidate_id=case.candidate_id,
        arm=step.arm,
        attempt=attempt,
        input_digests=digests,
        match_count=len(MATCH.findall(execution.output)) if counted else None,
        outcome=outcome(execution),
        duration_seconds=round(execution.seconds, 2),
        # Only reviewed text from the case goes in the record. The log keeps the rest.
        detail=detail,
    )
