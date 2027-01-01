import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditor.records import load_record
from auditor.replay import case as cases
from auditor.replay import container
from auditor.replay.case import Case
from auditor.replay.container import Execution
from auditor.replay.runner import (
    explain,
    layout,
    outcome,
    problems,
    refused,
    replay,
    to_record,
    wrap_answer,
)

FOLDER = Path(__file__).parents[1] / "cases" / "plotroom-483"
CASE = Case.model_validate_json((FOLDER / "linux.json").read_bytes())
STEPS = {step.name: step for step in CASE.steps}


HUGE = f"{'9' * 4301} passed in 0.28s\n"
"""A test can print this. Python refuses to read a number that long."""


def recorded(name):
    """The macOS baseline's log for one step."""
    _, *sections = re.split(
        r"^---- (\w+)\n", (FOLDER / "results.txt").read_text(), flags=re.MULTILINE
    )
    log = dict(zip(sections[::2], sections[1::2], strict=True))[name]
    return Execution(1 if " failed in " in log else 0, log, 0.5)


def test_linux_case_uses_the_same_sources_as_the_macos_baseline():
    script = (FOLDER / "run.sh").read_text()
    for source in CASE.sources.values():
        assert source.sha256 in script
        assert source.url.rpartition("/")[2] in script
    for step in CASE.steps:
        assert step.test_id.rpartition("::")[2] in script


@pytest.mark.parametrize("name", STEPS)
def test_macos_baseline_meets_the_linux_expectations(name):
    assert problems(STEPS[name], recorded(name)) == []


@pytest.mark.parametrize(
    ("step", "log"),
    [
        ("omit", "control"),  # The expected failure disappeared.
        ("before", "after"),
        ("omit", "before"),  # It failed, but for another reason.
        ("control", "original"),  # The plugin matched nothing.
        ("original", "omit"),
    ],
)
def test_a_different_result_is_reported(step, log):
    assert problems(STEPS[step], recorded(log))


@pytest.mark.parametrize(
    ("status", "output", "expected"),
    [
        (0, "1 passed in 0.28s\n", "passed"),
        (1, "1 failed in 0.43s\n", "failed"),
        (0, "1 passed, 1 warning in 0.43s\n", "passed"),
        (1, "1 failed, 2 warnings in 0.43s\n", "failed"),
        (1, "1 passed, 1 error in 0.30s\n", "error"),
        (1, "1 failed, 1 error in 0.30s\n", "error"),
        (0, "1 skipped in 0.10s\n", "error"),
        (5, "no tests ran in 0.01s\n", "error"),
        (137, "", "error"),
        (2, "!!!! KeyboardInterrupt !!!!\n1 passed in 0.28s\n", "error"),
        (0, "1 passed in 0.28s\n!!!! _pytest.outcomes.Exit: enough !!!!\n", "error"),
        (1, "1 failed in 0.28s\n! _pytest.outcomes.Exit: a\nb !\n", "error"),
        (0, "!!!! KeyboardInterrupt !!!!\n1 passed in 0.28s\n", "passed"),
        (None, "1 passed in 0.28s\n", "timeout"),
        (container.STOPPED, "1 passed in 0.28s\n", "error"),
        *((status, HUGE, "error") for status in (0, 1, container.STOPPED)),
        (None, HUGE, "timeout"),
    ],
    ids=lambda value: str(value)[:30],
)
def test_outcome(status, output, expected):
    assert outcome(Execution(status, output, 1.0)) == expected


def test_warnings_do_not_change_the_result():
    execution = Execution(0, "1 passed, 2 warnings in 0.43s\n", 0.5)
    assert problems(STEPS["original"], execution) == []


def test_run_record_keeps_the_match_count_but_not_the_log():
    record = to_record(CASE, STEPS["omit"], recorded("omit"), {"base": "0" * 64}, "why")
    loaded = load_record(record.model_dump_json())
    assert (loaded.arm, loaded.outcome, loaded.match_count) == ("change", "failed", 3)
    assert loaded.detail == "why"


def test_run_record_names_its_attempt():
    record = to_record(CASE, STEPS["omit"], recorded("omit"), {"base": "0" * 64}, None, 3)
    assert (record.attempt, record.id) == (3, f"{CASE.candidate_id}-linux-change-3")


CROFT = Case.model_validate_json((FOLDER.parent / "croft-release-label/linux.json").read_bytes())
SOURCES = {"base": Path("/base"), "fixed": Path("/fixed")}


def test_src_layout_takes_the_app_and_the_tests_from_their_own_versions():
    assert layout(CASE, STEPS["before"], SOURCES) == {
        "/work": Path("/fixed"),
        "/app": Path("/base/src"),
    }


def test_src_layout_can_take_the_app_from_a_deeper_folder():
    deeper = CASE.model_copy(update={"app_folder": "service/src"})
    assert layout(deeper, STEPS["before"], SOURCES)["/app"] == Path("/base/service/src")


@pytest.mark.parametrize("folder", ["../other", "/etc", "service/../../other", "service/", ""])
def test_the_app_folder_stays_inside_the_source(folder):
    with pytest.raises(ValidationError):
        Case.model_validate({**CASE.model_dump(), "app_folder": folder})


def test_in_place_layout_puts_the_newer_test_file_over_the_older_app():
    step = CROFT.steps[0]
    assert layout(CROFT, step, SOURCES) == {"/work": Path("/base")}
    mixed = step.model_copy(update={"tests": "fixed"})
    assert layout(CROFT, mixed, SOURCES) == {
        "/work": Path("/base"),
        "/work/scripts/tests/test_release_now.py": Path("/fixed/scripts/tests/test_release_now.py"),
    }


def test_wrapping_leaves_the_source_alone_and_records_the_difference(tmp_path):
    step, fake = CROFT.steps[1], CROFT.fake_answer
    source = "\n" * (fake.line - 1) + f'ANSWER = {{"{fake.field}": "abc"}}\n'
    file = tmp_path / "base" / step.test_file
    file.parent.mkdir(parents=True)
    file.write_text(source)
    mounts = wrap_answer(CROFT, step, {"base": tmp_path / "base"}, tmp_path / "new", tmp_path)
    assert file.read_text() == source
    assert "auditor_wrap" in mounts[f"/work/{step.test_file}"].read_text()
    changed = (tmp_path / "wrapped.diff").read_text().splitlines()
    assert [line[0] for line in changed[3:]] == ["-", "+"]


def test_an_unused_fake_answer_is_reported_even_if_the_test_passes():
    control = Execution(0, "1 passed in 0.10s\n", 0.5)
    assert problems(CROFT.steps[1], control) == ["expected 1 matched fields, got 0"]


@pytest.fixture
def docker(monkeypatch, tmp_path):
    """Simulate downloads and Docker. Each step gives its recorded macOS log, or a replacement."""
    calls = {"checks": 0, "runs": 0, "logs": {}}

    def check(*_):
        calls["checks"] += 1

    def run(*_):
        # Every step makes as many runs as it has attempts before the next isolation check.
        calls["runs"] += 1
        name = CASE.steps[calls["checks"] - 1].name
        found = calls["logs"].get(name, recorded(name))
        return found.pop(0) if isinstance(found, list) else found

    monkeypatch.setattr(cases, "fetch", lambda name, *_: tmp_path / name)
    monkeypatch.setattr(cases, "requirements", lambda *_: "")
    monkeypatch.setattr(cases, "install", lambda *_: None)
    monkeypatch.setattr(container, "pull", lambda _: None)
    monkeypatch.setattr(container, "check_isolation", check)
    monkeypatch.setattr(container, "run", run)
    return calls


def test_replay_repeats_every_step_and_writes_the_finding(docker, tmp_path):
    out = tmp_path / "out"
    assert replay(FOLDER / "linux.json", out, 3)
    assert (docker["checks"], docker["runs"]) == (5, 15)
    logs = {f"{name}-{n}.log" for name in STEPS for n in (1, 2, 3)}
    records = {
        f"run-{arm}-{n}.json" for arm in ("original", "control", "change") for n in (1, 2, 3)
    }
    assert {file.name for file in out.iterdir()} == logs | records | {"finding.json"}
    finding = load_record((out / "finding.json").read_bytes())
    assert finding.observation == "replay_failed"
    saved = {load_record((out / name).read_bytes()).id for name in records}
    assert len(finding.run_ids) == 9
    assert set(finding.run_ids) == saved


def test_an_unrelated_failure_is_not_written_as_replay_failed(docker, tmp_path):
    log = recorded("omit").output.replace("assert [] == ['passed']", "KeyError: 'other'")
    docker["logs"]["omit"] = Execution(1, log, 0.5)
    assert not replay(FOLDER / "linux.json", tmp_path / "out", 2)
    finding = load_record((tmp_path / "out" / "finding.json").read_bytes())
    assert finding.observation == "inconclusive"


@pytest.mark.parametrize("status", [None, container.STOPPED], ids=["too long", "too much"])
@pytest.mark.parametrize(("arm", "name"), [("control", "control"), ("change", "omit")])
@pytest.mark.parametrize("which", [[1], [1, 2, 3]], ids=["one attempt", "every attempt"])
def test_a_stopped_attempt_is_never_counted_or_compared(docker, tmp_path, status, arm, name, which):
    good = recorded(name)
    # What it had printed so far: a summary, one field and one refused request, all misleading.
    field = "control" if arm == "control" else "omit"
    seen = f"{HUGE}{field} 2026-03-10 /repos/a/b/pulls/4 merge_commit_sha\nrequest GET /x 503\n"
    stopped = Execution(status, seen, 0.5)
    docker["logs"][name] = [stopped if n in which else good for n in (1, 2, 3)]
    out = tmp_path / "out"
    assert not replay(FOLDER / "linux.json", out, 3)

    finding = load_record((out / "finding.json").read_bytes())
    assert finding.observation == "inconclusive"
    assert not any("times in the control step" in text for text in finding.limits)
    for n in (1, 2, 3):
        run = load_record((out / f"run-{arm}-{n}.json").read_bytes())
        if n in which:
            result = "timeout" if status is None else "error"
            wanted = "passed" if arm == "control" else "failed"
            assert (run.outcome, run.match_count) == (result, None)
            assert run.detail == f"expected {wanted}, got {result}"
            assert (out / f"{name}-{n}.log").read_text() == seen
        else:
            assert (run.outcome, run.match_count) == (outcome(good), 3)


def test_a_reused_folder_keeps_no_old_results_but_keeps_other_files(docker, tmp_path):
    out = tmp_path / "out"
    replay(FOLDER / "linux.json", out, 3)
    (out / "wrapped.diff").touch()
    kept = {"notes.txt", "run-notes.json", "omit-notes.log"}
    for name in kept:
        (out / name).touch()
    # A folder whose name looks like a result is not ours to delete.
    (out / "omit-9.log").mkdir()
    kept.add("omit-9.log")
    docker["checks"] = 0
    replay(FOLDER / "linux.json", out, 1)
    logs = {f"{name}-1.log" for name in STEPS}
    records = {f"run-{arm}-1.json" for arm in ("original", "control", "change")}
    assert {file.name for file in out.iterdir()} == logs | records | {"finding.json"} | kept


@pytest.mark.parametrize("repeat", [0, -1])
def test_replay_refuses_fewer_than_one_attempt(docker, tmp_path, repeat):
    with pytest.raises(ValueError, match="at least 1"):
        replay(FOLDER / "linux.json", tmp_path / "out", repeat)
    assert docker["runs"] == 0
    assert not (tmp_path / "out").exists()


OPEN = Case.model_validate_json(
    CROFT.model_copy(
        update={
            "reviewed_failure": "KeyError: 'sha'",
            "steps": [s.model_copy(update={"expect": None}) for s in CROFT.steps if s.arm],
        }
    ).model_dump_json()
)
FOUND = "control 2026-03-10 /repos/a/b/pulls/4 merge_commit_sha\n"


@pytest.mark.parametrize(
    ("step", "status", "output", "expected"),
    [
        (0, 0, "1 passed in 0.1s\n", None),
        (0, 1, "1 failed in 0.1s\n", "already fails"),
        (1, 0, "1 passed in 0.1s\n", "never used a fake answer"),
        (2, 0, "other host a.invalid\n1 passed in 0.1s\n", "but with host a.invalid."),
        (2, 0, FOUND + "1 passed in 0.1s\n", None),
        (2, 1, FOUND + "KeyError: 'sha'\n1 failed in 0.1s\n", "KeyError: 'sha'"),
        (2, 1, FOUND + "KeyError: 'other'\n1 failed in 0.1s\n", "not for the reason"),
        (2, 1, FOUND + "KeyError: 'sha'\n2 failed in 0.1s\n", "one at a time"),
        (2, 1, FOUND + "KeyError: 'sha'\n1 error in 0.1s\n", "no usable result"),
        (2, None, FOUND, "no usable result"),
        (2, container.STOPPED, FOUND + "1 passed in 0.1s\n", "printed too much"),
    ],
)
def test_a_drafted_step_says_why_it_ended_as_it_did(step, status, output, expected):
    text = explain(OPEN, OPEN.steps[step], Execution(status, output, 0.1), [])
    assert text == expected if expected is None else expected in text


def test_a_reason_that_the_control_log_also_holds_explains_nothing():
    failed = Execution(1, FOUND + "KeyError: 'sha'\n1 failed in 0.1s\n", 0.1)
    control = Execution(0, "KeyError: 'sha'\n1 passed in 0.1s\n", 0.1)
    assert "not for the reason" in explain(OPEN, OPEN.steps[2], failed, [control])


def test_only_new_requests_that_the_fake_refused_are_reported():
    control = Execution(0, "request GET /a 200\nrequest POST /graphql 200\nrequest GET /b 404\n", 1)
    change = Execution(1, control.output + "request POST /graphql 503\nrequest GET /c 200\n", 1)
    assert refused(change, [control]) == ["POST /graphql (503)"]
    assert refused(control, [control]) == []
    assert refused(Execution(1, "request GET /d error\n", 1), [control]) == ["GET /d (error)"]


def test_two_refused_requests_to_one_path_are_told_apart():
    old, new = (f"request GET /search 404 {digit * 16}\n" for digit in "ab")
    control = Execution(0, old, 1)
    assert refused(Execution(0, old + new + new, 1), [control]) == ["GET /search (404)"]
    assert refused(Execution(0, old + old, 1), [control]) == []


def test_a_refused_path_with_spaces_is_reported_too():
    change = Execution(0, "request GET /repos/a/b/contents/my file.txt 404\n", 1)
    assert refused(change, [Execution(0, "", 1)]) == ["GET /repos/a/b/contents/my file.txt (404)"]


@pytest.mark.parametrize("status", [None, container.STOPPED])
def test_requests_are_not_compared_with_a_test_that_was_stopped(status):
    whole, asked = Execution(0, "", 1), "request GET /d error\n"
    assert refused(Execution(1, asked, 1), [whole])
    assert refused(Execution(status, asked, 1), [whole]) == []
    assert refused(Execution(1, asked, 1), [whole, Execution(status, "", 1)]) == []


def test_a_status_too_long_to_read_is_no_request():
    assert refused(Execution(1, f"request GET /d {'9' * 4301}\n", 1), []) == []


SUBTESTS = """
import unittest

class TestIt(unittest.TestCase):
    def test_all_pass(self):
        for number in range(2):
            with self.subTest(number=number):
                self.assertLess(number, 5)

    def test_one_fails(self):
        for number in range(2):
            with self.subTest(number=number):
                self.assertEqual(number, 0)

    def test_two_fail(self):
        for number in range(3):
            with self.subTest(number=number):
                self.assertEqual(number, 0)

    def test_one_is_skipped(self):
        with self.subTest():
            self.skipTest("not today")
"""


@pytest.mark.parametrize(
    ("name", "wanted"),
    [
        ("test_all_pass", "passed"),
        ("test_one_fails", "failed"),
        ("test_two_fail", "failed"),
        ("test_one_is_skipped", "error"),
    ],
)
def test_the_results_of_a_test_with_subtests_are_read(tmp_path, name, wanted):
    """pytest writes "1 passed, 2 subtests passed". The tool once read that as no result at all."""
    (tmp_path / "test_it.py").write_text(SUBTESTS)
    command = [sys.executable, "-m", "pytest", "-qs", "--tb=short", "-p", "no:cacheprovider"]
    command.append(f"test_it.py::TestIt::{name}")
    done = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)
    execution = Execution(done.returncode, done.stdout, 0.1)
    assert outcome(execution) == wanted, done.stdout
    case = CASE.model_copy(update={"reviewed_failure": "AssertionError: 1 != 0"})
    step = STEPS["omit"].model_copy(update={"expect": None})
    passed = Execution(0, "1 passed in 0.1s\n", 0.1)
    if name == "test_one_fails":
        assert explain(case, step, execution, [passed]) == case.reviewed_failure
    if name == "test_two_fail":
        assert "2 tests or subtests failed" in explain(case, step, execution, [passed])


def test_a_file_with_a_byte_order_mark_can_be_wrapped(tmp_path):
    """The detector reads such a file, so a person could approve a test that then never ran."""
    step, fake = CROFT.steps[1], CROFT.fake_answer
    file = tmp_path / "base" / step.test_file
    file.parent.mkdir(parents=True)
    source = "\n" * (fake.line - 1) + f'ANSWER = {{"{fake.field}": "abc"}}\n'
    file.write_text(source, encoding="utf-8-sig")
    mounts = wrap_answer(CROFT, step, {"base": tmp_path / "base"}, tmp_path / "new", tmp_path)
    assert ast.parse(mounts[f"/work/{step.test_file}"].read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("summary", "wanted"),
    [
        ("1 failed, 2 passed in 0.1s", "failed"),
        ("1 failed, 2 passed, 3 warnings, 4 subtests passed in 0.1s", "failed"),
        ("1 failed, 1 skipped, 1 subtests passed in 0.1s", "error"),
        ("1 failed, 1 xfailed in 0.1s", "error"),
        ("1 failed, 1 xpassed in 0.1s", "error"),
        ("1 failed, 1 deselected in 0.1s", "error"),
        ("1 failed, 1 passed, 1 subtests skipped in 0.1s", "error"),
    ],
)
def test_a_failure_beside_a_result_that_shows_nothing_is_not_used(summary, wanted):
    assert outcome(Execution(1, summary + "\n", 0.1)) == wanted


def test_what_a_test_prints_cannot_command_the_terminal(docker, tmp_path, capsys):
    codes = "\x1b[2J\x1b]0;title\x07\x9b31m\u202e\rfalse text\n"
    log = codes + recorded("omit").output.replace("assert [] == ['passed']", "KeyError: 'x'")
    docker["logs"]["omit"] = Execution(1, log, 0.5)
    assert not replay(FOLDER / "linux.json", tmp_path / "out", 1)
    said = capsys.readouterr().out
    assert "KeyError" in said
    assert "\\x1b[2J" in said
    assert not {"\x1b", "\x07", "\x9b", "\u202e", "\r"} & set(said)
    # The saved log keeps what the test printed.
    assert (tmp_path / "out" / "omit-1.log").read_bytes() == log.encode()
