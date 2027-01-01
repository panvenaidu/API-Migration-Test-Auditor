"""Check the path from a project to a report. Docker is simulated, so nothing really runs."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tarfile
from decimal import Decimal
from fractions import Fraction
from http.client import IncompleteRead
from pathlib import Path

import pytest
from pydantic import ValidationError

from auditor import cli
from auditor.audit import run as audits
from auditor.audit import workspace
from auditor.audit.draft import build_case, linux_wheel
from auditor.audit.suggest import tests_using as find_tests
from auditor.audit.workspace import Approval, Audit, Workspace, is_about
from auditor.discover.detector import RULES, Project, SourceFile, load_rules
from auditor.records import load_record
from auditor.replay import case as cases
from auditor.replay import container
from auditor.replay.container import Execution
from auditor.replay.runner import HTTP_PLUGIN

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests/fixtures/audit"
SAVED = ROOT / "evaluation/audits"
RAN = ROOT / "evaluation/results/audit"
REPOSITORY, COMMIT = "https://github.com/fixture/shipper", "1" * 40
ROUTE = "/repos/{owner}/{repo}/pulls/{pull_number}"
FIRST = "shipper-github-2026-03-10-pull-merge-commit-sha-1"
MATCH = f"control 2026-03-10 {ROUTE} merge_commit_sha\n"
FAILURE = "AssertionError: assert 'Not merged'"
REAL_CHECK = container.check_isolation
"""The fixture docker replaces it."""
PASSED = Execution(0, MATCH + "1 passed in 0.01s\n", 0.1)
FAILED = Execution(1, MATCH + f"E   {FAILURE} == 'x'\n1 failed in 0.01s\n", 0.1)


def pack(folder, target):
    with tarfile.open(target, "w:gz") as tar:
        tar.add(folder, "shipper", filter=lambda i: None if "__pycache__" in i.name else i)
    return target


@pytest.fixture
def docker(monkeypatch):
    """Simulate Docker. The test passes, except where a test sets another result for an arm."""
    calls = {"runs": 0, "control": PASSED, "omit": PASSED}

    def run(image, command, mounts, env):
        calls["runs"] += 1
        plain = Execution(0, "1 passed in 0.01s\n", 0.1)
        return calls[env["AUDITOR_MODE"]] if "AUDITOR_MODE" in env else plain

    monkeypatch.setattr(audits.shutil, "which", lambda name: name)
    monkeypatch.setattr(cases, "install", lambda *_: None)
    monkeypatch.setattr(container, "pull", lambda _: None)
    monkeypatch.setattr(container, "check_isolation", lambda *_: None)
    monkeypatch.setattr(container, "run", run)
    return calls


@pytest.fixture
def work(tmp_path, docker):
    """A new audit of the broken made-up project."""
    archive = pack(FIXTURES / "broken", tmp_path / "a.tar.gz")
    folder = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    assert cli.main(["audit", str(folder), *args]) == audits.WAITING
    assert docker["runs"] == 0
    return folder


def audit(work, *extra):
    return cli.main(["audit", str(work), *extra])


def approve(work, candidate=FIRST):
    return cli.main(["approve", str(work), candidate, "--reviewer", "A person"])


def fill(work, candidate=FIRST, **changes):
    file = work / "cases" / candidate / "draft.json"
    file.write_text(json.dumps(json.loads(file.read_text()) | changes))


def finding(work, candidate=FIRST):
    return load_record((work / "results" / candidate / "finding.json").read_bytes())


def test_the_first_run_only_reads_and_leaves_the_route_blank(work):
    draft = json.loads((work / "cases" / FIRST / "draft.json").read_text())
    assert draft["test_id"] == "tests/test_notes.py::test_announces_the_merge"
    assert (draft["adapter"], draft["api_version"]) == ("dictionary", "2026-03-10")
    assert draft["route"] is None
    assert ROUTE in draft["route_choices"]
    page = (work / "report.html").read_text()
    assert page.count("A person must fill in: route.") == 3
    assert "Suspected, not tested" in page
    assert "Replay verdict" not in page


def test_a_blank_draft_cannot_be_approved(work, capsys):
    assert approve(work) == audits.FAILED
    assert "still empty: route" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"route": "/repos/{owner}/{repo}/issues"}, "is not a route of"),
        ({"route": ROUTE, "api_version": "2022-11-28"}, "is older than"),
        ({"route": ROUTE, "test_id": "tests/test_notes.py::test_missing"}, "connects this test"),
        ({"route": ROUTE, "test_id": "../outside.py::test_x"}, "test_id"),
        ({"route": ROUTE, "adapter": None}, "cannot change this kind"),
    ],
)
def test_a_wrong_draft_cannot_be_approved(work, capsys, changes, message):
    fill(work, **changes)
    assert approve(work) == audits.FAILED
    assert message in capsys.readouterr().err
    assert not (work / "cases" / FIRST / "approval.json").exists()


NO_DURATION = ["inf", "+inf", "-inf", "Infinity", "NaN", "-1", "-0.5", "1e999", "-1e999", "ten", ""]
# Negative, but a float rounds each of them to -0.0. The last one is too small for Decimal too.
NO_DURATION += ["-1e-999", "-0." + "0" * 400 + "1", "-1e-99999999999999999999"]


def approve_after(work, *minutes):
    return cli.main(["approve", str(work), FIRST, "--reviewer", "A person", *minutes])


@pytest.mark.parametrize("before", [False, True], ids=["new", "approved before"])
@pytest.mark.parametrize("minutes", NO_DURATION)
def test_a_time_that_is_no_duration_saves_no_approval(work, capsys, minutes, before):
    fill(work, route=ROUTE)
    if before:
        assert approve_after(work, "--minutes", "15") == audits.DONE
    files = everything(work)
    with pytest.raises(SystemExit) as stopped:
        approve_after(work, f"--minutes={minutes}")
    assert stopped.value.code == 2
    assert "argument --minutes: must be a number, 0 or more" in capsys.readouterr().err
    assert everything(work) == files


def test_a_negative_time_after_a_space_is_refused_too(work):
    """argparse takes -1 for a value here, and -inf for an unknown option."""
    fill(work, route=ROUTE)
    for minutes in ("-1", "-inf"):
        with pytest.raises(SystemExit) as stopped:
            approve_after(work, "--minutes", minutes)
        assert stopped.value.code == 2
    assert not (work / "cases" / FIRST / "approval.json").exists()


@pytest.mark.parametrize(
    ("given", "saved"),
    [([], None), (["0"], 0), (["-0"], 0), (["0.5"], 0.5), (["15"], 15), (["1e-3"], 0.001)],
    ids=["left out", "0", "-0", "0.5", "15", "1e-3"],
)
def test_a_real_duration_or_none_is_saved_and_counts(work, docker, given, saved):
    fill(work, route=ROUTE)
    assert approve_after(work, *(["--minutes", *given] if given else [])) == audits.DONE
    approval = json.loads((work / "cases" / FIRST / "approval.json").read_text())
    assert approval["minutes"] == saved
    assert not str(approval["minutes"]).startswith("-")
    audit(work)
    assert docker["runs"] == 9


@pytest.mark.parametrize(
    "minutes", [Decimal("-1e-999"), Fraction(-1, 10**999)], ids=["Decimal", "Fraction"]
)
def test_another_kind_of_number_cannot_hide_its_sign(work, capsys, minutes):
    """Pydantic would make a float of it first, and that is -0.0."""
    fill(work, route=ROUTE)
    assert audits.approve(work, RULES, FIRST, "A person", minutes) == audits.FAILED
    assert "minutes" in capsys.readouterr().err
    assert not (work / "cases" / FIRST / "approval.json").exists()


@pytest.mark.parametrize("minutes", ["inf", "-inf", "nan", "-1"])
def test_the_approval_itself_refuses_a_time_that_is_no_duration(work, capsys, minutes):
    """Also without the command line: when it is made, saved over an older one, or read."""
    fill(work, route=ROUTE)
    assert approve_after(work, "--minutes", "15") == audits.DONE
    file = work / "cases" / FIRST / "approval.json"
    before = file.read_bytes()
    assert audits.approve(work, RULES, FIRST, "A person", float(minutes)) == audits.FAILED
    assert "minutes" in capsys.readouterr().err
    assert file.read_bytes() == before
    changed = json.dumps(json.loads(before) | {"minutes": float(minutes)})
    with pytest.raises(ValueError, match="minutes"):
        Approval.model_validate_json(changed)


def write_minutes(work, number):
    """Put a number into a saved approval exactly as written, as a person could with an editor."""
    fill(work, route=ROUTE)
    assert approve_after(work, "--minutes", "15") == audits.DONE
    file = work / "cases" / FIRST / "approval.json"
    text = file.read_text()
    assert text.count('"minutes": 15.0,') == 1
    file.write_text(text.replace('"minutes": 15.0,', f'"minutes": {number},'))
    return file


BELOW_ZERO = ["-1", "-0.5", "-1e-999", "-1E-999", "-0." + "0" * 400 + "1"]
BELOW_ZERO += ["-0.10e-999", "-1e-99999999999999999999"]


@pytest.mark.parametrize("number", [*BELOW_ZERO, "1e999", "-1e999", "NaN", "Infinity", '"-1e-999"'])
def test_a_saved_approval_with_no_real_duration_is_refused_and_runs_nothing(
    work, docker, capsys, number
):
    file = write_minutes(work, number)
    before = file.read_bytes()
    with pytest.raises(ValidationError, match="minutes"):
        Approval.model_validate_json(before)
    with pytest.raises(ValidationError, match="minutes"):
        Workspace(work, RULES).valid_approval(FIRST)
    capsys.readouterr()
    assert audit(work) == audits.FAILED
    assert "minutes" in capsys.readouterr().err
    assert docker["runs"] == 0
    assert not (work / "results").exists()
    assert file.read_bytes() == before


@pytest.mark.parametrize(
    ("number", "read"),
    [("null", None), ("0", 0), ("0.0", 0), ("-0.0", 0), ("-0", 0), ("-0e-999", 0)]
    + [("0.5", 0.5), ("15", 15), ("1e-3", 0.001), ("1e-999", 0)],
)
def test_a_saved_approval_with_a_real_duration_or_none_still_counts(work, docker, number, read):
    write_minutes(work, number)
    approval = Workspace(work, RULES).valid_approval(FIRST)
    assert approval is not None
    assert approval.minutes == read
    audit(work)
    assert docker["runs"] == 9


def test_every_saved_approval_still_loads():
    files = sorted(SAVED.glob("*/cases/*/approval.json"))
    assert len(files) == 7
    for file in files:
        approval = Approval.model_validate_json(file.read_bytes())
        assert approval.minutes is None
        assert approval.model_dump(mode="json", exclude_unset=True) == json.loads(file.read_text())


def test_a_complete_draft_still_waits_for_approval(work, docker):
    fill(work, route=ROUTE)
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 0


def test_an_approved_case_runs_nine_times_and_reaches_the_report(work, docker):
    fill(work, route=ROUTE)
    assert approve(work) == audits.DONE
    assert audit(work) == audits.WAITING  # The other two still wait.
    assert docker["runs"] == 9
    found = finding(work)
    assert (found.observation, found.review) == ("no_regression_observed", None)
    (test,) = found.evidence
    assert test.url == f"{REPOSITORY}/blob/{COMMIT}/tests/test_notes.py#L16"
    page = (work / "report.html").read_text()
    assert page.count("Replay verdict: ") == 1
    assert "No problem seen" in page
    assert "Allowed to run by A person" in page
    assert "Suspected, not tested" in page
    assert test.url in page
    assert page.count("<h3>In short</h3>") == 1
    assert "The app reads it in src/shipper/notes.py" in page
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9  # A finished case does not run again,
    audit(work, "--again")
    assert docker["runs"] == 18  # unless someone asks.


def finished(work, monkeypatch, reply):
    """The report of a finished audit whose AI model gives this reply."""

    def ask(*_):
        if isinstance(reply, Exception):
            raise reply
        return {"message": {"content": reply}}

    monkeypatch.setattr(audits.local_model, "ollama", ask)
    fill(work, route=ROUTE)
    approve(work)
    assert audit(work, "--explain-with-ai") == audits.WAITING
    return (work / "report.html").read_text()


def test_ai_text_is_marked_and_changes_no_answer(work, monkeypatch):
    page = finished(work, monkeypatch, "It puts `merge_commit_sha` into a message.")
    assert "into a message. <small>[Written by AI (qwen3.5:9b)." in page
    assert "It has no say in the verdict" in page
    assert finding(work).observation == "no_regression_observed"
    audit(work)
    assert "Written by AI" not in (work / "report.html").read_text()


@pytest.mark.parametrize(
    ("reply", "said"),
    [
        ("It calls `made_up`.", "failed the check"),
        (OSError("no Ollama"), "because no Ollama"),
        (IncompleteRead(b"{"), "because IncompleteRead"),
        (None, "no AI text"),
        ("", "failed the check"),
    ],
    ids=["made up", "no Ollama", "stopped halfway", "no text", "empty text"],
)
def test_without_good_ai_text_the_fixed_text_stays(work, monkeypatch, capsys, reply, said):
    page = finished(work, monkeypatch, reply)
    assert "Written by AI" not in page
    assert "The app reads it in src/shipper/notes.py" in page
    assert said in capsys.readouterr().err


def test_a_failure_counts_only_after_a_person_accepts_the_reason(work, docker, capsys):
    docker["omit"] = FAILED
    fill(work, route=ROUTE)
    approve(work)
    assert audit(work) == audits.WAITING
    assert finding(work).observation == "inconclusive"
    assert "copy the reason into reviewed_failure" in capsys.readouterr().out
    fill(work, reviewed_failure=FAILURE)
    approve(work)
    audit(work)
    assert finding(work).observation == "replay_failed"


@pytest.mark.parametrize("changed", ["draft", "packages"])
def test_a_change_after_approval_stops_the_run_and_hides_the_result(work, docker, changed):
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    if changed == "draft":
        fill(work, test_id="tests/test_notes.py::test_shows_the_title")
    else:
        (work / "cases/requirements.txt").write_text("other==1.0\n")
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9
    page = (work / "report.html").read_text()
    assert "Something changed after the approval" in page
    assert "Replay verdict: " not in page


def test_an_approval_covers_the_package_list_that_the_draft_names(work, docker):
    """Not the usual list, when the draft picks another one."""
    usual, chosen = work / "cases/requirements.txt", work / "cases/pinned.txt"
    chosen.write_bytes(usual.read_bytes())
    fill(work, route=ROUTE, requirements=chosen.name)
    approve(work)
    audit(work)
    assert docker["runs"] == 9
    saved = Workspace(work, RULES)

    usual.write_text("other==1.0\n")  # Nothing uses this list, so nothing changed.
    assert saved.finished(FIRST)

    packages = cases.pinned_packages(chosen.read_text()).splitlines(keepends=True)
    chosen.write_text("".join(packages[1:]))
    assert not saved.finished(FIRST)
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9
    page = (work / "report.html").read_text()
    assert "Something changed after the approval" in page
    assert "Replay verdict: " not in page

    approve(work)
    audit(work)
    assert docker["runs"] == 18
    assert saved.finished(FIRST)


def test_a_missing_package_list_voids_the_approval_and_cannot_be_approved(work, docker, capsys):
    chosen = work / "cases/pinned.txt"
    chosen.write_bytes((work / "cases/requirements.txt").read_bytes())
    fill(work, route=ROUTE, requirements=chosen.name)
    approve(work)
    chosen.unlink()
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 0
    assert "Something changed after the approval" in (work / "report.html").read_text()
    assert approve(work) == audits.FAILED
    assert "pinned.txt" in capsys.readouterr().err


@pytest.mark.parametrize("moved", [{"fake_line": 22}, {"fake_file": "tests/test_other.py"}])
def test_a_draft_cannot_change_another_fake_answer_than_its_candidate(work, docker, capsys, moved):
    """The report points at the candidate's fake answer, so that is the one that must change."""
    places = {
        (spot.path, spot.line)
        for candidate in Workspace(work, RULES).candidates()
        for spot in candidate.locations
        if spot.role == "mock"
    }
    assert ("tests/test_notes.py", 22) in places  # Real, but it belongs to another candidate.
    fill(work, route=ROUTE, **moved)
    assert approve(work) == audits.FAILED
    assert "is about the fake answer at tests/test_notes.py, line 17" in capsys.readouterr().err
    assert not (work / "cases" / FIRST / "approval.json").exists()


@pytest.mark.parametrize("which", ["draft", "candidate"])
def test_an_older_approval_of_another_fake_answer_no_longer_counts(work, docker, which):
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    saved = Workspace(work, RULES)
    assert saved.finished(FIRST)
    if which == "draft":
        fill(work, fake_line=22)
    else:
        file = work / "candidates" / f"{FIRST}.json"
        record = json.loads(file.read_text())
        for spot in record["locations"]:
            spot["line"] = 22 if spot["role"] == "mock" else spot["line"]
        file.write_text(json.dumps(record))
    # As the tool wrote it before it compared the two places.
    text = saved.approval_for(FIRST, "A person", None).model_dump_json()
    for file in (saved.approval_file(FIRST), saved.results(FIRST) / "approval.txt"):
        file.write_text(text)
    assert not saved.finished(FIRST)
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9
    assert "Replay verdict: " not in (work / "report.html").read_text()


def test_an_approval_covers_the_candidate(work, docker, capsys):
    """It names the rule that is applied and the code lines that the report shows."""
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    saved = Workspace(work, RULES)
    file = work / "candidates" / f"{FIRST}.json"
    before = file.read_text()
    record = json.loads(before)
    next(s for s in record["locations"] if s["role"] == "field_read")["line"] += 1
    file.write_text(json.dumps(record))
    assert not saved.finished(FIRST)
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9
    file.write_text(before)
    assert saved.finished(FIRST)


@pytest.mark.parametrize("legacy", [True, False])
def test_another_rule_in_a_candidate_stops_the_audit(work, docker, capsys, legacy):
    """The same fake answer, but another field and other routes would be changed."""
    fill(work, route=ROUTE)
    approve(work)
    if legacy:
        forget_the_candidate(work)
    file = work / "candidates" / f"{FIRST}.json"
    file.write_text(json.dumps(json.loads(file.read_text()) | {"rule_id": OTHER_RULE}))
    assert audit(work) == audits.FAILED
    assert "not the candidate its name says" in capsys.readouterr().err
    assert docker["runs"] == 0


OTHER_RULE = "github-2026-03-10-assignee"


def forget_the_candidate(work):
    """Turn the approval into one that the tool wrote before it covered the candidate."""
    file = work / "cases" / FIRST / "approval.json"
    old = json.loads(file.read_text())
    old.pop("candidate_sha256", None)
    file.write_text(json.dumps(old))
    copy = work / "results" / FIRST / "approval.txt"
    if copy.exists():
        copy.write_bytes(file.read_bytes())


def test_an_older_approval_still_counts_when_nothing_changed(work, docker):
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    forget_the_candidate(work)
    assert Workspace(work, RULES).finished(FIRST)
    audit(work)
    assert docker["runs"] == 9
    assert "Replay verdict: " in (work / "report.html").read_text()


def test_a_result_from_other_packages_does_not_come_back_with_an_older_approval(work, docker):
    """The old tool approved the usual list A while list B ran. Then B is replaced by A."""
    usual, chosen = work / "cases/requirements.txt", work / "cases/pinned.txt"
    packages = cases.pinned_packages(usual.read_text()).splitlines(keepends=True)
    chosen.write_text("".join(packages[1:]))
    fill(work, route=ROUTE, requirements=chosen.name)
    approve(work)
    audit(work)
    forget_the_candidate(work)
    results = work / "results" / FIRST
    for file in (work / "cases" / FIRST / "approval.json", results / "approval.txt"):
        edit(file, requirements_sha256=cases.sha256(usual))
    saved = Workspace(work, RULES)
    assert not saved.finished(FIRST)

    # The digest fits again, but no person ever approved the list that the draft names.
    chosen.write_bytes(usual.read_bytes())
    assert saved.valid_approval(FIRST) is None
    assert review(work) == audits.FAILED
    assert audit(work) == audits.WAITING
    assert docker["runs"] == 9
    assert "A person must approve it again" in (work / "report.html").read_text()

    approve(work)
    audit(work)
    assert docker["runs"] == 18
    assert saved.finished(FIRST)


def test_a_result_counts_only_if_its_runs_used_the_approved_input(work, docker):
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    saved, results = Workspace(work, RULES), work / "results" / FIRST
    digests = json.loads((results / "run-change-2.json").read_text())["input_digests"]
    for name in ("base", "requirements.txt"):
        edit(results / "run-change-2.json", input_digests=digests | {name: "0" * 64})
        assert not saved.finished(FIRST)
    edit(results / "run-change-2.json", input_digests=digests)
    assert saved.finished(FIRST)
    for file in results.glob("run-*.json"):
        file.unlink()
    assert not saved.finished(FIRST)


@pytest.mark.parametrize(
    "other", [{"commit": "2" * 40}, {"repository": "https://github.com/someone/shipper"}]
)
def test_a_candidate_of_another_project_or_commit_stops_the_audit(work, docker, capsys, other):
    edit(work / "candidates" / f"{FIRST}.json", **other)
    assert audit(work) == audits.FAILED
    assert "belongs to another project or commit" in capsys.readouterr().err


BUG = "confirmed_current_bug"
BASIS = "Read shipper/notes.py: a merged change is announced as <not merged>."


def review(work, verdict=BUG, candidate=FIRST, basis=BASIS):
    given = ["--reviewer", "A person", "--verdict", verdict, "--basis", basis]
    return cli.main(["review", str(work), candidate, *given])


@pytest.fixture
def failed(work, docker):
    """An audit with one result: failure shown."""
    docker["omit"] = FAILED
    fill(work, route=ROUTE, reviewed_failure=FAILURE)
    approve(work)
    audit(work)
    assert finding(work).observation == "replay_failed"
    return work


def test_a_review_reaches_the_report_and_never_touches_the_result(failed, capsys):
    before = (failed / "results" / FIRST / "finding.json").read_bytes()
    assert "Not done yet" in (failed / "report.html").read_text()
    assert review(failed) == audits.DONE
    audit(failed)
    assert "A person reviewed it: Confirmed: a bug today" in capsys.readouterr().out
    page = (failed / "report.html").read_text()
    assert 'Replay verdict: <strong class="bad">Failure shown' in page
    assert "Human review: Confirmed: a bug today (A person, " in page
    assert "announced as &lt;not merged&gt;" in page
    assert (failed / "results" / FIRST / "finding.json").read_bytes() == before


def test_a_review_survives_the_same_result_but_not_another_one(failed, docker, capsys):
    review(failed)
    audit(failed, "--again")
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()
    docker["omit"] = PASSED
    capsys.readouterr()
    audit(failed, "--again")
    assert "The result changed after its review" in capsys.readouterr().out
    page = (failed / "report.html").read_text()
    assert "Confirmed: a bug today" not in page
    assert (failed / "cases" / FIRST / "review.json").exists()


def test_a_new_replay_that_fails_keeps_the_reviewed_result(failed, monkeypatch, capsys):
    """The old result was deleted first, so a lost connection took a reviewed result away."""

    def files():
        return {file.name: file.read_bytes() for file in (failed / "results" / FIRST).iterdir()}

    review(failed)
    before = files()
    with monkeypatch.context() as broken:
        broken.setattr(cases, "install", lambda *_: (_ for _ in ()).throw(OSError()))
        assert audit(failed, "--again") == audits.FAILED
    assert "It could not be run: OSError" in capsys.readouterr().out
    assert files() == before
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()
    audit(failed)
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()
    audit(failed, "--again")
    assert [folder.name for folder in (failed / "results").iterdir()] == [FIRST]


TIMEOUT = Execution(None, MATCH, 120.0)
SHOWN = 'Replay verdict: <strong class="bad">Failure shown'


@pytest.mark.parametrize(
    ("broken", "arms", "why"),
    [
        (TIMEOUT, "all", "original attempt 1 says nothing, because it reached the time limit"),
        (TIMEOUT, "omit", "omit attempt 1 says nothing, because it reached the time limit"),
        (Execution(137, "", 0.1), "all", "without a result of the test (exit status 137)"),
        (Execution(137, MATCH + "1 passed in 0.01s\n", 0.1), "control", "(exit status 137)"),
        (Execution(1, "docker: the daemon is gone\n", 0.1), "all", "(exit status 1)"),
        (Execution(3, "INTERNALERROR> OSError\n", 0.1), "omit", "(exit status 3)"),
        (Execution(5, "no tests ran in 0.01s\n", 0.1), "all", "(exit status 5)"),
        (Execution(container.STOPPED, "x", 0.1), "omit", "it printed too much"),
        (Execution(2, "1 error in 0.01s\n", 0.1), "all", "could not start the unchanged test"),
    ],
    ids=[
        "nine timeouts",
        "three timeouts",
        "no memory",
        "killed after the summary",
        "Docker is gone",
        "pytest broke",
        "no test",
        "too much text",
        "the disk is full",
    ],
)
def test_a_new_replay_without_a_usable_result_keeps_the_reviewed_one(
    failed, docker, monkeypatch, capsys, broken, arms, why
):
    """These come back as normal records, so they replaced a reviewed result with nothing."""
    review(failed)
    before, run = result_files(failed), container.run
    with monkeypatch.context() as trouble:
        if arms == "all":
            trouble.setattr(container, "run", lambda *_: broken)
        else:
            trouble.setitem(docker, arms, broken)
        assert audit(failed, "--again") == audits.FAILED
    assert container.run is run
    assert result_files(failed) == before
    assert [folder.name for folder in (failed / "results").iterdir()] == [FIRST]
    said = capsys.readouterr().out
    page = (failed / "report.html").read_text()
    for text in (said, page):
        assert "This is the earlier result, because the new replay failed." in text
        assert why in text
    assert SHOWN in page
    assert "Confirmed: a bug today" in page
    audit(failed)
    page = (failed / "report.html").read_text()
    assert "the new replay failed" not in page
    assert "Confirmed: a bug today" in page


@pytest.mark.parametrize(
    "output",
    ["2 failed in 0.01s\n", "1 failed, 1 skipped in 0.01s\n", "1 skipped in 0.01s\n"],
    ids=["two failures", "a failure and a skipped test", "a skipped test"],
)
def test_a_new_replay_that_came_to_an_end_replaces_the_result(failed, docker, output):
    """An inconclusive answer is an answer. It must not hide behind an earlier, clearer one."""
    review(failed)
    docker["omit"] = Execution(int("failed" in output), MATCH + output, 0.1)
    audit(failed, "--again")
    assert finding(failed).observation == "inconclusive"
    page = (failed / "report.html").read_text()
    assert SHOWN not in page
    assert "Confirmed: a bug today" not in page


def test_a_first_replay_that_ran_out_of_time_is_still_shown(work, docker):
    docker["omit"] = TIMEOUT
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    assert finding(work).observation == "inconclusive"
    assert "no usable result (timeout)" in (work / "report.html").read_text()


class Killed(BaseException):
    """Stands for a killed process: no code of ours handles it, and what it left stays."""


def result_files(work):
    return {file.name: file.read_bytes() for file in (work / "results" / FIRST).iterdir()}


@pytest.mark.parametrize(
    "stopped",
    [Execution(None, "", 120), Execution(125, "Docker could not start the worker", 0.1)],
    ids=["timeout", "worker error"],
)
def test_an_unusable_rerun_keeps_the_reviewed_result(failed, monkeypatch, capsys, stopped):
    assert review(failed) == audits.DONE
    before = result_files(failed)
    monkeypatch.setattr(container, "run", lambda *_: stopped)

    assert audit(failed, "--again") == audits.FAILED
    assert "the new replay gave no usable comparison" in capsys.readouterr().out
    assert result_files(failed) == before
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()


def test_a_failed_rerun_does_not_publish_a_result_from_an_earlier_approval(failed, monkeypatch):
    assert review(failed) == audits.DONE
    before = result_files(failed)

    def install(*_):
        fill(failed, reviewed_failure="Another reason")
        assert approve(failed) == audits.DONE
        raise OSError("worker unavailable")

    monkeypatch.setattr(cases, "install", install)
    assert audit(failed, "--again") == audits.FAILED
    assert result_files(failed) == before
    page = (failed / "report.html").read_text()
    assert audits.CHANGED in page
    assert "Confirmed: a bug today" not in page


def test_a_cached_result_is_checked_again_after_later_cases(failed, monkeypatch):
    assert review(failed) == audits.DONE
    before, frozen = result_files(failed), Workspace.frozen

    def change_during_later_case(self, candidate_id):
        if candidate_id == SECOND:
            fill(failed, reviewed_failure="Another reason")
            assert approve(failed) == audits.DONE
        return frozen(self, candidate_id)

    monkeypatch.setattr(Workspace, "frozen", change_during_later_case)
    assert audit(failed) == audits.WAITING
    assert result_files(failed) == before
    page = (failed / "report.html").read_text()
    assert audits.CHANGED in page
    assert "Confirmed: a bug today" not in page


def test_a_rename_that_fails_puts_the_reviewed_result_back(failed, monkeypatch, capsys):
    """The old result was deleted before the new folder got its name."""
    review(failed)
    before, rename = result_files(failed), Path.rename

    def broken(self, target):
        if ".new-" in self.name:
            raise OSError("disk trouble")
        return rename(self, target)

    with monkeypatch.context() as trouble:
        trouble.setattr(Path, "rename", broken)
        assert audit(failed, "--again") == audits.FAILED
    assert "disk trouble" in capsys.readouterr().out
    assert result_files(failed) == before
    assert [folder.name for folder in (failed / "results").iterdir()] == [FIRST]
    audit(failed)
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()


@pytest.mark.parametrize("stale", [False, True], ids=["approved", "stale approval"])
@pytest.mark.parametrize("step", [1, 2, 3], ids=["before", "between", "after"])
def test_an_audit_that_is_killed_while_it_changes_the_results_loses_nothing(
    failed, docker, monkeypatch, step, stale
):
    """A killed process cleans up nothing, so the next audit has to do it. Putting back what was
    there needs no approval. Only a new replay does."""
    review(failed)
    before, rename, rmtree = result_files(failed), Path.rename, shutil.rmtree
    left = {"steps": step}

    def killed_at(action):
        def run(*args, **options):
            if not left["steps"]:
                raise Killed
            if action is rename or str(args[0]).endswith(".old"):
                left["steps"] -= 1
                if not left["steps"]:
                    raise Killed
            return action(*args, **options)

        return run

    with monkeypatch.context() as trouble:
        trouble.setattr(Path, "rename", killed_at(rename))
        trouble.setattr(shutil, "rmtree", killed_at(rmtree))
        with pytest.raises(Killed):
            audit(failed, "--again")
    assert len(list((failed / "results").iterdir())) == 2  # Two whole results, one is hidden.
    draft, runs = failed / "cases" / FIRST / "draft.json", docker["runs"]
    approved = draft.read_bytes()
    if stale:
        fill(failed, reviewed_failure="Another reason")
    audit(failed)
    assert [folder.name for folder in (failed / "results").iterdir()] == [FIRST]
    assert (result_files(failed) == before) or step == 3
    if stale:
        page = (failed / "report.html").read_text()
        assert "A person must approve it again" in page
        assert "Confirmed: a bug today" not in page
        draft.write_bytes(approved)
        audit(failed)
    assert docker["runs"] == runs
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()


def everything(work):
    """All files of an audit, so nothing can change without being noticed."""
    return {file: file.read_bytes() for file in work.rglob("*") if file.is_file()}


@pytest.mark.parametrize("exists", [False, True], ids=["new folder", "existing empty folder"])
def test_only_one_audit_initializes_a_folder(tmp_path, monkeypatch, capsys, exists):
    archive = pack(FIXTURES / "broken", tmp_path / "archive.tar.gz")
    folder = tmp_path / "work"
    if exists:
        folder.mkdir()
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    initial_fill, competing = Workspace.fill, []

    def attempt_both(self, *args_for_fill):
        if not competing:
            competing.append(None)
            before = everything(folder)
            competing[0] = audit(folder, *args)
            assert everything(folder) == before
        return initial_fill(self, *args_for_fill)

    monkeypatch.setattr(Workspace, "fill", attempt_both)
    assert audit(folder, *args) == audits.WAITING
    assert competing == [audits.FAILED]
    assert "another audit works on it now" in capsys.readouterr().err


def test_a_second_audit_changes_nothing_while_the_first_one_works(
    failed, docker, monkeypatch, capsys
):
    """It once wrote a report without the reviewed result, because it could not replay the case."""
    review(failed)
    audit(failed)
    before, runs, run = everything(failed), docker["runs"], container.run
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()
    seen = []

    def second(*args):
        now = everything(failed)
        assert before.items() <= now.items()  # Only the unfinished results are new.
        seen.append([audit(failed), audit(failed, "--again"), review(failed)])
        assert everything(failed) == now
        return run(*args)

    monkeypatch.setattr(container, "run", second)
    audit(failed, "--again")
    assert seen == [[audits.FAILED] * 3] * 9
    assert capsys.readouterr().err.count("another audit works on it now") == 27
    assert docker["runs"] == runs + 9
    assert "Confirmed: a bug today" in (failed / "report.html").read_text()


def test_a_killed_audit_does_not_block_the_next_one(failed):
    code = (
        "import sys, time; from pathlib import Path; from auditor.audit.workspace import Workspace\n"
        "with Workspace(*map(Path, sys.argv[1:])).claimed():\n"
        "    print('claimed', flush=True); time.sleep(60)"
    )
    command = [sys.executable, "-c", code, str(failed), str(RULES)]
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as other:
        assert other.stdout.readline() == "claimed\n"
        assert audit(failed) == audits.FAILED
        other.kill()
    assert audit(failed) == audits.WAITING


@pytest.mark.parametrize("approved", [True, False], ids=["approved again", "only changed"])
@pytest.mark.parametrize("moment", ["before the case is built", "before it runs", "while it runs"])
def test_a_result_never_belongs_to_a_draft_that_changed_meanwhile(
    failed, docker, monkeypatch, moment, approved
):
    """The approval was read again after the case was built, so a result of the first draft could
    carry the approval of the second one."""
    folder, target = failed / "cases" / FIRST, failed / "results" / FIRST / "approval.txt"
    first, seen = (folder / "approval.json").read_bytes(), []

    def meanwhile(module, name):
        real = getattr(module, name)

        def changed(*args, **options):
            if not seen:
                seen.append(moment)
                fill(failed, reviewed_failure="Another reason")
                assert not approved or approve(failed) == audits.DONE
            return real(*args, **options)

        return changed

    where = {
        "before the case is built": (workspace, "build_case"),
        "before it runs": (audits, "replay"),
        "while it runs": (container, "run"),
    }
    with monkeypatch.context() as other:
        other.setattr(*where[moment], meanwhile(*where[moment]))
        assert audit(failed, "--again") == audits.WAITING
    assert seen
    assert target.read_bytes() == first
    assert finding(failed).observation == "replay_failed"  # The first draft names the reason.
    page = (failed / "report.html").read_text()
    assert audits.CHANGED in page
    assert "Failure shown" not in page.partition("Suspected, not tested")[2]

    runs = docker["runs"]
    audit(failed)
    if approved:
        assert docker["runs"] == runs + 9
        assert target.read_bytes() == (folder / "approval.json").read_bytes() != first
        assert finding(failed).observation == "inconclusive"  # The second draft names another.
    else:
        assert (docker["runs"], target.read_bytes()) == (runs, first)
        assert "A person must approve it again" in (failed / "report.html").read_text()


def approve_again(work):
    fill(work, reviewed_failure="Another reason")
    assert approve(work) == audits.DONE


def change_the_draft(work):
    fill(work, reviewed_failure="Another reason")


def change_the_packages(work):
    packages = work / "cases/requirements.txt"
    packages.write_text(packages.read_text() + "# another list\n")


def change_the_candidate(work):
    edit(work / "candidates" / f"{FIRST}.json", coverage_gaps=["Something else"])


def change_the_archive(work):
    (work / "source.tar.gz").write_bytes(b"another archive")


def withdraw_the_approval(work):
    (work / "cases" / FIRST / "approval.json").unlink()


def break_the_draft(work):
    (work / "cases" / FIRST / "draft.json").write_text("{")


CHANGES = [
    approve_again,
    change_the_draft,
    change_the_packages,
    change_the_candidate,
    change_the_archive,
    withdraw_the_approval,
    break_the_draft,
]


def hidden(work, before):
    """The report has no verdict on the first case, and its old result and review are still there."""
    page = (work / "report.html").read_text()
    assert audits.CHANGED in page
    assert SHOWN not in page
    assert "Confirmed: a bug today" not in page
    assert before.items() <= everything(work).items()
    return page


def history(work):
    folders = work / "results" / FIRST, work / "cases" / FIRST / "review.json"
    return {
        file: text
        for file, text in everything(work).items()
        if set(folders) & {file, *file.parents}
    }


@pytest.mark.parametrize("fault", ["out of time", "an error"])
@pytest.mark.parametrize("change", CHANGES)
def test_a_result_that_went_stale_during_a_failed_replay_is_not_shown(
    failed, monkeypatch, capsys, change, fault
):
    """The new replay fails, so the earlier result would stay. But its approval is gone."""
    review(failed)
    before, seen = history(failed), []

    def meanwhile(*_):
        if not seen:
            seen.append(change(failed))
        if fault == "an error":
            raise RuntimeError("Docker is gone")
        return TIMEOUT

    monkeypatch.setattr(container, "run", meanwhile)
    capsys.readouterr()
    assert audit(failed, "--again") == audits.FAILED
    assert seen
    hidden(failed, before)
    assert "failure shown" not in capsys.readouterr().out


@pytest.mark.parametrize("change", CHANGES)
def test_a_saved_result_that_goes_stale_while_a_later_case_runs_is_not_shown(
    failed, docker, monkeypatch, capsys, change
):
    """The first case needs no replay, so its result was read at the start, long before the report
    was written. The second case is new and runs."""
    review(failed)
    docker["omit"] = PASSED
    fill(failed, SECOND, route=ROUTE)
    assert approve(failed, SECOND) == audits.DONE
    before, run, seen = history(failed), container.run, []

    def meanwhile(*args):
        if not seen:
            seen.append(change(failed))
        return run(*args)

    monkeypatch.setattr(container, "run", meanwhile)
    capsys.readouterr()
    audit(failed)
    assert seen
    page = hidden(failed, before)
    assert "failure shown" not in capsys.readouterr().out
    # The archive and the package list belong to both cases.
    both = change in (change_the_packages, change_the_archive)
    assert ("No problem seen" in page) != both


def test_a_result_of_a_previous_approval_is_named_and_not_shown(failed, monkeypatch):
    review(failed)
    before = history(failed)
    change_the_draft(failed)
    audit(failed)
    assert f"must approve it again.{audits.EARLIER}" in (failed / "report.html").read_text()
    approve(failed)
    monkeypatch.setattr(cases, "install", lambda *_: (_ for _ in ()).throw(OSError("no network")))
    assert audit(failed) == audits.FAILED
    page = (failed / "report.html").read_text()
    assert f"no network{audits.EARLIER}" in page
    assert SHOWN not in page
    assert history(failed) == before


def test_an_approval_covers_the_candidate_that_was_checked(work, monkeypatch, capsys):
    """The candidate changes between the first look and the copy. The case was built from the first
    one, and the approval covered the second one, which points at another fake answer."""
    fill(work, route=ROUTE)
    real, file = Workspace.frozen, work / "candidates" / f"{FIRST}.json"

    def meanwhile(self, candidate_id):
        record = json.loads(file.read_text())
        next(s for s in record["locations"] if s["role"] == "mock")["line"] += 1
        file.write_text(json.dumps(record))
        return real(self, candidate_id)

    monkeypatch.setattr(Workspace, "frozen", meanwhile)
    assert approve(work) == audits.FAILED
    assert "is about the fake answer at" in capsys.readouterr().err
    assert not (work / "cases" / FIRST / "approval.json").exists()


def test_the_report_shows_the_candidate_that_was_approved_and_ran(work, monkeypatch):
    """The candidate changes and is approved after the audit read its list of candidates."""
    fill(work, route=ROUTE)
    approve(work)
    real, seen = Workspace.frozen, []

    def meanwhile(self, candidate_id):
        if not seen:
            seen.append(True)
            edit(work / "candidates" / f"{FIRST}.json", reasons=["The newer reason"])
            assert approve(work) == audits.DONE
        return real(self, candidate_id)

    monkeypatch.setattr(Workspace, "frozen", meanwhile)
    given, evidence = [], audits.with_evidence
    monkeypatch.setattr(
        audits, "with_evidence", lambda *args: given.append(args[0]) or evidence(*args)
    )
    audit(work)
    assert [candidate.reasons for candidate in given] == [["The newer reason"]]
    assert "No problem seen" in (work / "report.html").read_text()


def test_an_approval_covers_the_draft_that_was_checked(work, monkeypatch):
    """The draft changes after its checks. The approval must not cover the new one."""
    fill(work, route=ROUTE)
    connect = audits.connect

    def changed(*args):
        steps = connect(*args)
        fill(work, test_id="tests/test_notes.py::test_missing")
        return steps

    monkeypatch.setattr(audits, "connect", changed)
    assert approve(work) == audits.DONE
    assert audits.Workspace(work, RULES).valid_approval(FIRST) is None


def test_a_review_is_void_when_the_runs_or_packages_differ_behind_the_same_answer(work, docker):
    def shown():
        return "Confirmed: a bug today" in (work / "report.html").read_text()

    docker["omit"] = Execution(1, MATCH + "2 failed in 0.01s\n", 0.1)
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    answer = finding(work)
    review(work)
    audit(work, "--again")
    assert shown()

    docker["omit"] = Execution(1, MATCH + "3 failed in 0.01s\n", 0.1)
    audit(work, "--again")
    assert (finding(work), shown()) == (answer, False)

    review(work)
    audit(work)
    assert shown()
    packages = work / "cases/requirements.txt"
    packages.write_text(packages.read_text() + "# another list\n")
    approve(work)
    audit(work)
    assert (finding(work), shown()) == (answer, False)


def test_a_review_needs_a_result_a_known_candidate_and_a_basis(work, capsys):
    assert review(work) == audits.FAILED
    assert "has no result to review" in capsys.readouterr().err
    assert review(work, candidate="other-1") == audits.FAILED
    assert review(work, basis="  ") == 1
    assert not list(work.glob("cases/*/review.json"))
    with pytest.raises(SystemExit):
        review(work, verdict="surely_a_bug")


def edit(file, **changes):
    file.write_text(json.dumps(json.loads(file.read_text()) | changes))


def shown(work):
    """What the report shows, without a new replay."""
    saved = Workspace(work, RULES)
    return audits.result(saved, saved.candidate(FIRST))


SECOND = FIRST.removesuffix("1") + "2"


def lose_a_run(folder):
    (folder / "run-control-2.json").unlink()


def add_a_run(folder):
    shutil.copy(folder / "run-control-2.json", folder / "run-control-9.json")
    edit(folder / "run-control-9.json", id="another-run", attempt=9)


def take_a_run_of_another_candidate(folder):
    edit(folder / "run-control-2.json", candidate_id=SECOND)


def belong_to_another_candidate(folder):
    for file in folder.glob("*.json"):
        edit(file, candidate_id=SECOND)


def hold_two_results(folder):
    shutil.copytree(folder, folder / "more")
    for file in (folder / "more").glob("*.json"):
        edit(file, id=f"more-{file.stem}")
    runs = [f"more-{file.stem}" for file in (folder / "more").glob("run-*.json")]
    edit(folder / "more" / "finding.json", run_ids=runs)


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        (lose_a_run, "which was not found"),
        (add_a_run, "no finding uses these runs: another-run"),
        (take_a_run_of_another_candidate, "uses runs of another case"),
        (belong_to_another_candidate, f"not the one result of {FIRST}"),
        (hold_two_results, f"not the one result of {FIRST}"),
    ],
)
def test_a_damaged_result_is_neither_reviewed_nor_shown(failed, capsys, damage, message):
    folder = failed / "results" / FIRST
    damage(folder)
    assert (folder / "approval.txt").exists()
    assert review(failed) == audits.FAILED
    assert message in capsys.readouterr().err
    assert not (failed / "cases" / FIRST / "review.json").exists()
    with pytest.raises(ValueError, match=message):
        shown(failed)


def test_a_review_covers_every_run_wherever_it_is_saved(failed):
    folder = failed / "results" / FIRST
    (folder / "deeper").mkdir()
    moved = (folder / "run-control-2.json").rename(folder / "deeper" / "other-name.json")

    assert review(failed) == audits.DONE
    assert shown(failed).finding.review.verdict == BUG
    edit(moved, duration_seconds=99.0)
    assert shown(failed).finding.review.verdict == BUG
    edit(moved, match_count=7)
    assert shown(failed).finding.review is None


def test_a_review_that_someone_wrote_into_the_result_still_shows(failed, capsys):
    by_hand = {"reviewer": "By hand", "reviewed": "2026-12-24", "verdict": "not_a_bug"}
    edit(failed / "results" / FIRST / "finding.json", review=by_hand | {"basis": "Read the code."})
    audit(failed)
    assert "By hand reviewed it" in capsys.readouterr().out
    review(failed)  # A review with the command counts more, and does not touch the other one.
    audit(failed)
    assert "A person reviewed it: Confirmed: a bug today" in capsys.readouterr().out

    # When the newer review is void, the older one must not come back as if it were current.
    edit(failed / "results" / FIRST / "run-control-2.json", match_count=7)
    files = [failed / "results" / FIRST / "finding.json", failed / "cases" / FIRST / "review.json"]
    before = [file.read_bytes() for file in files]
    audit(failed)
    out = capsys.readouterr().out
    assert "The result changed after its review" in out and "reviewed it:" not in out
    assert "Human review: Not done yet" in (failed / "report.html").read_text()
    assert [file.read_bytes() for file in files] == before


def test_a_result_whose_approval_is_void_cannot_be_reviewed(failed, capsys):
    fill(failed, reviewed_failure=None)
    assert review(failed) == audits.FAILED
    assert "has no result to review" in capsys.readouterr().err


def test_another_archive_is_refused(work, docker, capsys):
    fill(work, route=ROUTE)
    approve(work)
    pack(FIXTURES / "fixed", work / "source.tar.gz")
    assert audit(work) == audits.FAILED
    assert "expected sha256" in capsys.readouterr().err
    assert docker["runs"] == 0


@pytest.mark.parametrize(
    ("status", "output", "why"),
    [
        (1, "isolation problems: memory.max is max\n", "isolation problems: memory.max is max"),
        (125, "Unable to find image\ndocker: no such image\n", "docker: no such image"),
        (None, " \n", "the container said nothing"),
    ],
    ids=["a missing limit", "Docker itself", "nothing"],
)
def test_a_tool_problem_is_not_a_result(work, monkeypatch, capsys, status, output, why):
    monkeypatch.setattr(container, "run", lambda *_, **__: Execution(status, output, 0.1))
    monkeypatch.setattr(container, "check_isolation", REAL_CHECK)
    fill(work, route=ROUTE)
    approve(work)
    assert audit(work) == audits.FAILED
    page = (work / "report.html").read_text()
    said = f"It could not be run: Isolation check failed. Nothing was replayed. The reason: {why}"
    assert said in page
    assert said in capsys.readouterr().out
    assert "Replay verdict: " not in page


def test_an_audit_keeps_to_one_project(work, capsys):
    assert audit(work, "--commit", "2" * 40) == audits.FAILED
    assert "another project or commit" in capsys.readouterr().err


def test_a_rule_that_changed_stops_the_audit_but_a_new_rule_does_not(work, tmp_path, capsys):
    rules = tmp_path / "rules"
    rules.mkdir()
    for file in RULES.glob("*.json"):
        (rules / file.name).write_text(file.read_text())
    extra = json.loads((RULES / "2026-03-10-rate-limit-rate.json").read_text())
    (rules / "new.json").write_text(json.dumps(extra | {"id": "new-rule"}))
    assert audit(work, "--rules", str(rules)) == audits.WAITING
    file = rules / "2026-03-10-rate-limit-rate.json"
    file.write_text(json.dumps(extra | {"summary": "Something else."}))
    assert audit(work, "--rules", str(rules)) == audits.FAILED
    assert "a rule changed" in capsys.readouterr().err


def test_a_failed_start_leaves_nothing_behind(tmp_path, capsys):
    folder = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(tmp_path / "none")]
    assert cli.main(["audit", str(folder), *args]) == audits.FAILED
    assert not folder.exists()
    assert cli.main(["audit", str(folder)]) == audits.FAILED
    assert "needs --repository and --commit" in capsys.readouterr().err


@pytest.fixture
def new(tmp_path, docker):
    """The command of a new audit in a folder that is not there, and one that cannot work."""
    archive = pack(FIXTURES / "broken", tmp_path / "a.tar.gz")

    def start(folder, archive=archive, commit=COMMIT):
        args = ["--repository", REPOSITORY, "--commit", commit, "--archive", str(archive)]
        return cli.main(["audit", str(folder), *args])

    return start


@pytest.mark.parametrize("there", [False, True], ids=["no folder", "an empty folder"])
@pytest.mark.parametrize("ends", ["well", "badly"])
def test_two_first_audits_never_share_a_folder(new, tmp_path, monkeypatch, capsys, there, ends):
    """Both once filled the same folder, and the one that failed deleted the files of the other."""
    folder, draft, seen = tmp_path / "work", workspace.write_draft, []
    if there:
        folder.mkdir()

    def meanwhile(*args):
        if not seen:
            now = everything(folder)
            assert now
            seen.append([new(folder), new(folder, tmp_path / "none")])
            assert everything(folder) == now
            if ends == "badly":
                raise OSError("disk trouble")
        return draft(*args)

    with monkeypatch.context() as other:
        other.setattr(workspace, "write_draft", meanwhile)
        assert new(folder) == (audits.WAITING if ends == "well" else audits.FAILED)
    assert seen == [[audits.FAILED] * 2]
    assert capsys.readouterr().err.count("another audit works on it now") == 2
    if ends == "badly":
        assert folder.exists() == there
        assert not everything(tmp_path / "work")
        assert new(folder) == audits.WAITING
    assert len(list(folder.glob("cases/*/draft.json"))) == 3


def test_a_first_audit_never_works_in_a_folder_that_was_removed(new, tmp_path, monkeypatch, capsys):
    """The other audit fails and removes the folder after this one opened it. A third one starts
    in a new folder with the same name. The lock of the old folder says nothing about that one."""
    folder, lock, seen = tmp_path / "work", workspace.fcntl.flock, []

    def meanwhile(*args):
        if not seen:
            seen.append(True)
            folder.rmdir()
            assert new(folder) == audits.WAITING
            seen.append(everything(folder))
        return lock(*args)

    monkeypatch.setattr(workspace.fcntl, "flock", meanwhile)
    assert new(folder, tmp_path / "none") == audits.FAILED
    assert "another audit works on it now" in capsys.readouterr().err
    assert everything(folder) == seen[1]


@pytest.mark.parametrize("commit", [COMMIT, "2" * 40], ids=["the same project", "another commit"])
def test_a_first_audit_goes_on_with_the_one_that_was_just_started(
    new, tmp_path, monkeypatch, capsys, commit
):
    folder, make, seen = tmp_path / "work", Workspace.make, []

    def meanwhile(self, repository):
        if not seen:
            seen.append(True)
            assert new(folder) == audits.WAITING
            seen.append(everything(folder))
        return make(self, repository)

    monkeypatch.setattr(Workspace, "make", meanwhile)
    same = commit == COMMIT
    assert new(folder, commit=commit) == (audits.WAITING if same else audits.FAILED)
    assert ("holds another project or commit" in capsys.readouterr().err) != same
    assert everything(folder) == seen[1]


def test_a_failed_start_removes_only_its_own_files(new, tmp_path, monkeypatch):
    """Someone can still put a file into the folder, because the lock only binds this tool."""
    folder = tmp_path / "work"

    def broken(*_):
        (folder / "mine.txt").write_text("keep")
        raise OSError("disk trouble")

    monkeypatch.setattr(workspace, "write_draft", broken)
    assert new(folder) == audits.FAILED
    assert [file.name for file in folder.iterdir()] == ["mine.txt"]


def test_a_folder_with_other_files_is_left_alone(tmp_path):
    (tmp_path / "mine.txt").write_text("keep")
    args = ["--repository", REPOSITORY, "--commit", COMMIT]
    assert cli.main(["audit", str(tmp_path), *args]) == audits.FAILED
    assert (tmp_path / "mine.txt").read_text() == "keep"


LEFT_BEHIND = [f".{FIRST}.old", f".{FIRST}.new-1234abcd", ".thing.old", ".thing.new-1234abcd"]


@pytest.mark.parametrize("command", ["audit", "review"])
@pytest.mark.parametrize(
    "record",
    [None, "", "{}", '{"auditReportVersion": 2, "vulnerabilities": {}}'],
    ids=["no audit.json", "an empty one", "an object", "the one of another tool"],
)
def test_nothing_in_a_folder_of_someone_else_is_touched(tmp_path, capsys, record, command):
    """The repair of results came before the check, so it deleted folders that only looked like
    ours. The lock itself writes nothing."""
    folder = tmp_path / "theirs"
    for name in (*LEFT_BEHIND, "thing"):
        (folder / "results" / name).mkdir(parents=True)
        (folder / "results" / name / "mine.txt").write_text(name)
    (folder / "candidates").mkdir()
    (folder / "candidates" / f"{FIRST}.json").write_text("mine")
    if record is not None:
        (folder / "audit.json").write_text(record)
    before = everything(folder)
    if command == "audit":
        args = ["--repository", REPOSITORY, "--commit", COMMIT]
        assert cli.main(["audit", str(folder), *args]) == audits.FAILED
    else:
        assert review(folder) == audits.FAILED
    assert everything(folder) == before
    assert sorted(f.name for f in (folder / "results").iterdir()) == sorted([*LEFT_BEHIND, "thing"])
    error = capsys.readouterr().err
    assert "not an audit" in error or "is not the one of an audit" in error


def test_the_repair_touches_only_results_of_this_audit(failed):
    results = failed / "results"
    for name in LEFT_BEHIND:
        (results / name).mkdir()
        (results / name / "file.txt").write_text(name)
    audit(failed)
    assert sorted(f.name for f in results.iterdir()) == sorted([FIRST, *LEFT_BEHIND[2:]])


def project_archive(tmp_path, app, test, **more):
    folder = tmp_path / "new"
    (folder / "tests").mkdir(parents=True)
    (folder / "app.py").write_text(app)
    for name, text in {"tests/test_app.py": test, **more}.items():
        (folder / name).write_text(text)
    return pack(folder, tmp_path / "new.tar.gz")


APP = 'V = "2026-03-10"\ndef f(get):\n    return get("/repos/a/b/pulls/4")["merge_commit_sha"]\n'


def test_finding_nothing_is_said_and_is_not_called_safe(tmp_path, docker, capsys):
    archive = project_archive(tmp_path, APP, "def test_x():\n    pass\n")
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    assert cli.main(["audit", str(tmp_path / "work"), *args]) == audits.DONE
    page = (tmp_path / "work/report.html").read_text()
    assert "Nothing to replay" in page
    assert "2 Python and\nJSON files were read" in page
    assert "No problem seen" not in page
    assert "does not prove the app safe" in capsys.readouterr().out


def test_an_unknown_kind_of_fake_is_not_supported_rather_than_suspected(tmp_path, docker):
    test = "def test_x():\n    assert make(merge_commit_sha='a')\n"
    archive = project_archive(tmp_path, APP, test)
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    # No person can unblock it, so nothing is waiting.
    assert cli.main(["audit", str(tmp_path / "work"), *args]) == audits.DONE
    page = (tmp_path / "work/report.html").read_text()
    assert "<h2>Not supported</h2>" in page
    assert "Suspected, not tested" not in page


def test_a_failure_does_not_count_when_the_fake_refused_a_new_request(tmp_path, docker):
    """The app looked for the value somewhere else. This fake cannot say whether that works."""
    test = "from httpx import MockTransport\ndef test_x():\n    f({'merge_commit_sha': 'a'})\n"
    archive = project_archive(tmp_path, APP, test)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    assert json.loads((work / "cases" / FIRST / "draft.json").read_text())["adapter"] == "httpx"
    fill(work, reviewed_failure=FAILURE)
    approve(work)
    docker["omit"] = FAILED
    audit(work)
    assert finding(work).observation == "replay_failed"
    new = Execution(1, FAILED.output + "request POST /graphql 503\n", 0.1)
    docker["omit"] = new
    audit(work, "--again")
    assert finding(work).observation == "inconclusive"
    assert "the fake answer refused: POST /graphql (503)" in (work / "report.html").read_text()


def run_here(tmp_path, monkeypatch):
    """Run the made-up test for real, with the real plugin but without Docker."""

    def run(image, command, mounts, env):
        done = subprocess.run(
            [sys.executable, *command[1:]],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=tmp_path / "new",
            env={"PATH": os.environ["PATH"], **env, "PYTHONPATH": str(plugins)},
        )
        return Execution(done.returncode, done.stdout, 0.1)

    plugins = tmp_path / "plugins"
    plugins.mkdir()
    shutil.copy(HTTP_PLUGIN, plugins / "auditor_http_answers.py")
    monkeypatch.setattr(container, "run", run)


FALLBACK_APP = """V = "2026-03-10"
def title(client):
    pull = client.get("/repos/a/b/pulls/4", headers={"X-GitHub-Api-Version": V}).json()
    sha = pull.get("merge_commit_sha")
    ASK
    return pull["title"]
"""
FALLBACK_TEST = """import httpx
from httpx import MockTransport
from app import title
def test_x():
    def reply(request):
        if request.url.path != "/repos/a/b/pulls/4":
            return httpx.Response(STATUS)
        return httpx.Response(200, json={"merge_commit_sha": "a", "title": "Ship it"})
    with httpx.Client(transport=MockTransport(reply), base_url="https://api.github.com") as client:
        assert title(client) == "Ship it"
"""


@pytest.mark.parametrize(
    ("ask", "status", "said"),
    [
        ('sha or client.post("/graphql")', 503, "POST /graphql (503)"),
        ('sha or client.get("/a path")', 404, "GET /a path (404)"),
        ('sha or client.get("/a%0Ab%0Dc%E2%80%A8d")', 404, "GET /a%0Ab%0Dc%E2%80%A8d (404)"),
        ('client.get("/search", params={"q": sha or "new"})', 404, "GET /search (404)"),
        ('client.post("/graphql", json={"q": sha or "new"})', 503, "POST /graphql (503)"),
        ('sha or client.post("/graphql")', 200, None),
        ('client.post("/graphql", json={"q": "same"})', 503, None),
    ],
    ids=[
        "new",
        "path with a space",
        "path with line breaks",
        "other query",
        "other body",
        "answered",
        "same in both",
    ],
)
def test_a_pass_does_not_count_when_the_fake_refused_a_new_request(
    tmp_path, docker, monkeypatch, ask, status, said
):
    """The app catches the refusal and the test passes."""
    app = FALLBACK_APP.replace("ASK", ask)
    test = FALLBACK_TEST.replace("STATUS", str(status))
    archive = project_archive(tmp_path, app, test)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    assert approve(work) == audits.DONE

    run_here(tmp_path, monkeypatch)
    audit(work)

    saved = [json.loads(f.read_text()) for f in (work / "results" / FIRST).glob("run-*.json")]
    assert len(saved) == 9
    assert {run["outcome"] for run in saved} == {"passed"}
    assert {run["match_count"] for run in saved if run["arm"] != "original"} == {1}
    assert finding(work).observation == ("inconclusive" if said else "no_regression_observed")
    page = (work / "report.html").read_text()
    if said:
        assert f"the fake answer refused: {said}" in page
    assert ("the fake answer refused" in page) == bool(said)
    assert ("No problem seen" in page) == (said is None)


TWO_ANSWERS_APP = """V = "2026-03-10"
import base64
import json
def shas(client):
    first = client.get("/repos/a/b/pulls/4").json()
    request = client.build_request("GET", "ADDRESS/repos/a/b/pulls/5")
    HEADER
    text = b"".join(client.send(request, stream=True).iter_bytes()).decode()
    second = json.loads(READ)
    return [first.get("merge_commit_sha"), second["merge_commit_sha"]]
"""
TWO_ANSWERS_TEST = """import httpx
from httpx import MockTransport
from app import V, shas
class Pieces(httpx.SyncByteStream):
    def __iter__(self):
        yield b'{"merge_commit_sha": "b"}'
def test_x():
    def reply(request):
        if request.url.path.endswith("5"):
            return httpx.Response(ANSWER)
        return httpx.Response(200, json={"merge_commit_sha": "a"})
    sent = {"X-GitHub-Api-Version": V}
    with httpx.Client(
        transport=MockTransport(reply), base_url="https://api.github.com", headers=sent
    ) as client:
        assert shas(client)[1] == "b"
"""
LINES = "200, text=" + repr('{"number": 5}\n{"merge_commit_sh\\u0061": "b"}')
PACKED = "200, text=" + repr(base64.b64encode(b'{"merge_commit_sha": "b"}').decode())
STREAM = "200, stream=Pieces()"
INSIDE = "200, json={'data': {'merge_commit_sha': 'b'}}"
BOTH = "200, json={'merge_commit_sha': 'a', 'data': {'merge_commit_sha': 'b'}}"
WHOLE = "200, json={'merge_commit_sha': 'b'}"
NO_RULE = "404, json={'merge_commit_sha': 'b'}"
LAST_LINE = "text.splitlines()[-1]"
DATA = "json.dumps(json.loads(text)['data'])"
MIRROR = "https://github.invalid"
NO_HEADER = "del request.headers['X-GitHub-Api-Version']"
OLDER = "request.headers['X-GitHub-Api-Version'] = '2022-11-28'"
LEFT = "may still be in it: GET /repos/a/b/pulls/5"
OTHER_HOST = "from another host: github.invalid"
UNCLEAR = "a clearly older API version. It sent: none"


@pytest.mark.parametrize(
    ("answer", "read", "address", "header", "observation", "said"),
    [
        (STREAM, "text", "", "", "inconclusive", LEFT),
        (LINES, LAST_LINE, "", "", "inconclusive", LEFT),
        (PACKED, "base64.b64decode(text)", "", "", "inconclusive", LEFT),
        (INSIDE, DATA, "", "", "inconclusive", LEFT),
        (BOTH, DATA, "", "", "inconclusive", LEFT),
        (LINES, LAST_LINE, MIRROR, "", "inconclusive", LEFT),
        (WHOLE, "text", MIRROR, "", "inconclusive", OTHER_HOST),
        (WHOLE, "text", MIRROR, NO_HEADER, "inconclusive", OTHER_HOST),
        (WHOLE, "text", MIRROR, OLDER, "inconclusive", OTHER_HOST),
        (LINES, LAST_LINE, MIRROR, OLDER, "inconclusive", LEFT),
        (WHOLE, "text", "", NO_HEADER, "inconclusive", UNCLEAR),
        (WHOLE, "text", "", OLDER, "no_regression_observed", ""),
        (STREAM, "text", "", OLDER, "no_regression_observed", ""),
        (NO_RULE, "text", "", "", "no_regression_observed", ""),
        (NO_RULE, "text", MIRROR, NO_HEADER, "no_regression_observed", ""),
        (WHOLE, "text", "", "", "replay_failed", ""),
    ],
    ids=[
        "stream",
        "JSON lines, escaped",
        "base64",
        "other place",
        "a copy is left",
        "JSON lines from another host",
        "other host",
        "other host, no version",
        "other host, older version",
        "JSON lines from another host, older version",
        "no version",
        "older version",
        "older version, stream",
        "a status without a rule",
        "another host, a status without a rule",
        "whole answer",
    ],
)
def test_a_pass_does_not_count_when_another_answer_kept_the_field(
    tmp_path, docker, monkeypatch, answer, read, address, header, observation, said
):
    """The first answer lost its field, so the count alone looked fine. This was "no problem seen",
    although the app breaks without the field. The last case shows that it does. An answer for the
    older version, or with a status that the rule does not name, really still has the field."""
    app = TWO_ANSWERS_APP.replace("READ", read).replace("ADDRESS", address)
    app = app.replace("HEADER", header or "pass")
    archive = project_archive(tmp_path, app, TWO_ANSWERS_TEST.replace("ANSWER", answer))
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    fill(work, reviewed_failure="KeyError: 'merge_commit_sha'")
    assert approve(work) == audits.DONE
    run_here(tmp_path, monkeypatch)
    audit(work, "--repeat", "1")
    page = (work / "report.html").read_text()
    assert ("No problem seen" in page) == (observation == "no_regression_observed")
    assert finding(work).observation == observation
    assert said in page
    if observation == "replay_failed":
        return
    saved = [json.loads(f.read_text()) for f in (work / "results" / FIRST).glob("run-*.json")]
    assert {run["outcome"] for run in saved} == {"passed"}
    (matches,) = {run["match_count"] for run in saved if run["arm"] != "original"}
    assert matches == (2 if answer == BOTH else 1)


@pytest.mark.parametrize(
    ("answer", "observation"),
    [
        ("{'merge_commit_sha': 'a', 'data': {'merge_commit_sha': 'b'}}", "inconclusive"),
        ("{'merge_commit_sha': 'a', 'data': {'sha': 'b'}}", "no_regression_observed"),
    ],
    ids=["a copy is left", "every copy is gone"],
)
def test_what_counts_is_the_answer_that_the_app_really_gets(
    tmp_path, docker, monkeypatch, answer, observation
):
    """One answer. The app takes the field, or else what stands in "data"."""
    app = (
        'V = "2026-03-10"\ndef sha(client):\n    body = client.get("/repos/a/b/pulls/4").json()\n'
        '    data = body["data"]\n'
        '    return body.get("merge_commit_sha") or data.get("merge_commit_sha") or data["sha"]\n'
    )
    test = (
        "import httpx\nfrom httpx import MockTransport\nfrom app import V, sha\ndef test_x():\n"
        f"    fake = MockTransport(lambda request: httpx.Response(200, json={answer}))\n"
        '    sent = {"X-GitHub-Api-Version": V}\n'
        '    with httpx.Client(transport=fake, base_url="https://api.github.com", headers=sent) as c:\n'
        "        assert sha(c)\n"
    )
    work = tmp_path / "work"
    archive = project_archive(tmp_path, app, test)
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    assert approve(work) == audits.DONE
    run_here(tmp_path, monkeypatch)
    audit(work, "--repeat", "1")
    saved = [json.loads(f.read_text()) for f in (work / "results" / FIRST).glob("run-*.json")]
    assert {run["outcome"] for run in saved} == {"passed"}
    assert {run["match_count"] for run in saved if run["arm"] != "original"} == {1}
    assert finding(work).observation == observation
    page = (work / "report.html").read_text()
    assert ("No problem seen" in page) == (observation == "no_regression_observed")
    assert ("may still be in it: GET /repos/a/b/pulls/4" in page) == (observation == "inconclusive")


STOPPING_APP = """V = "2026-03-10"
def sha(client):
    return client.get("/repos/a/b/pulls/4").json()["merge_commit_sha"]
"""
STOPPING_TEST = """import os
from pathlib import Path
import httpx
import pytest
from httpx import MockTransport
from app import V, sha
def trouble(kind):
    \"\"\"What the file TROUBLE asks for, in the arms that it names.\"\"\"
    file = Path("TROUBLE")
    asked, _, arms = file.read_text().partition(" in ") if file.exists() else ("", "", "")
    return asked == kind and os.environ.get("AUDITOR_MODE", "original") in arms
if trouble("load"):
    raise RuntimeError("no disk")
@pytest.fixture
def around():
    if trouble("setup"):
        raise OSError("no disk")
    yield
    if trouble("teardown"):
        raise OSError("no disk")
@pytest.mark.parametrize("number", [1, 2])
def test_x(number, around, request):
    if number == 1:
        if trouble("shouldfail"):
            request.session.shouldfail = "enough"
        return
    if trouble("exit"):
        pytest.exit("enough")
    if trouble("exit 0"):
        pytest.exit("enough", returncode=0)
    if trouble("exit 1"):
        pytest.exit("enough", returncode=1)
    if trouble("interrupt"):
        raise KeyboardInterrupt
    fake = MockTransport(lambda _: httpx.Response(200, json={"merge_commit_sha": "a"}))
    sent = {"X-GitHub-Api-Version": V}
    with httpx.Client(transport=fake, base_url="https://api.github.com", headers=sent) as client:
        assert sha(client) == "a"
"""


@pytest.fixture
def real(tmp_path, docker, monkeypatch):
    """A reviewed result of a made-up test with two cases, which real pytest ran."""
    archive = project_archive(tmp_path, STOPPING_APP, STOPPING_TEST)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    fill(work, reviewed_failure="KeyError: 'merge_commit_sha'")
    assert approve(work) == audits.DONE
    run_here(tmp_path, monkeypatch)
    audit(work, "--repeat", "1")
    assert finding(work).observation == "replay_failed"
    review(work)
    return work


STOPPED_EARLY = "something stopped pytest before it was done (exit status"


@pytest.mark.parametrize(
    ("trouble", "why"),
    [
        ("exit in original", f"original attempt 1 says nothing, because {STOPPED_EARLY} 2)"),
        ("exit in control", f"control attempt 1 says nothing, because {STOPPED_EARLY} 2)"),
        ("exit in omit", f"omit attempt 1 says nothing, because {STOPPED_EARLY} 2)"),
        ("interrupt in omit", f"{STOPPED_EARLY} 2)"),
        ("exit 0 in original control omit", f"{STOPPED_EARLY} 0)"),
        ("exit 0 in omit", f"{STOPPED_EARLY} 0)"),
        ("exit 1 in omit", f"{STOPPED_EARLY} 1)"),
        ("load in original", "pytest could not start the unchanged test"),
        ("load in control", "pytest could not load the test file"),
        ("load in omit", "pytest could not load the test file"),
        ("setup in original", "pytest could not start the unchanged test"),
        ("setup in control", "could not start the test, although the field was still there"),
        ("shouldfail in original", f"{STOPPED_EARLY} 1)"),
        ("shouldfail in control", f"{STOPPED_EARLY} 1)"),
        ("shouldfail in omit", f"{STOPPED_EARLY} 1)"),
    ],
)
def test_a_real_pytest_that_was_stopped_keeps_the_reviewed_result(
    real, tmp_path, capsys, trouble, why
):
    """The first case has passed by then, so pytest still says "1 passed"."""
    before = result_files(real)
    (tmp_path / "new" / "TROUBLE").write_text(trouble)
    capsys.readouterr()
    assert audit(real, "--again", "--repeat", "1") == audits.FAILED
    assert result_files(real) == before
    page = (real / "report.html").read_text()
    for text in (capsys.readouterr().out, page):
        assert "This is the earlier result, because the new replay failed." in text
        assert why in text
    assert SHOWN in page
    assert "Confirmed: a bug today" in page


@pytest.mark.parametrize(
    "trouble", ["teardown in original control omit", "teardown in original", "setup in omit"]
)
def test_a_real_pytest_that_came_to_an_end_with_an_error_replaces_the_result(
    real, tmp_path, trouble
):
    """An error after the test ran is an answer, though not a clear one. So is one in the setup of
    the arm without the field, because the setup itself may need the field."""
    before = result_files(real)
    (tmp_path / "new" / "TROUBLE").write_text(trouble)
    audit(real, "--again", "--repeat", "1")
    assert result_files(real) != before
    assert finding(real).observation == "inconclusive"
    page = (real / "report.html").read_text()
    assert SHOWN not in page
    assert "Confirmed: a bug today" not in page


@pytest.mark.parametrize(
    ("trouble", "kept"),
    [
        ("teardown in original", True),
        ("teardown in control", True),
        ("setup in control", True),
        ("setup in omit", False),
        ("teardown in omit", False),
        ("nothing", False),
    ],
)
def test_a_project_that_stops_at_the_first_error_keeps_the_reviewed_result(
    real, tmp_path, trouble, kept
):
    """With -x pytest leaves the second case out after an error in the first one."""
    before = result_files(real)
    (tmp_path / "new" / "pytest.ini").write_text("[pytest]\naddopts = -x\n")
    (tmp_path / "new" / "TROUBLE").write_text(trouble)
    done = audit(real, "--again", "--repeat", "1")
    assert (done == audits.FAILED) == kept
    assert (result_files(real) == before) == kept
    if trouble == "nothing":  # The failed test itself also stops pytest. That is its answer.
        assert finding(real).observation == "replay_failed"


def test_a_first_replay_that_was_stopped_never_looks_like_a_pass(tmp_path, docker, monkeypatch):
    """With exit status 0 it looked like a normal pass."""
    archive = project_archive(tmp_path, STOPPING_APP, STOPPING_TEST)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    approve(work)
    run_here(tmp_path, monkeypatch)
    (tmp_path / "new" / "TROUBLE").write_text("exit 0 in original control omit")
    audit(work, "--repeat", "1")
    saved = [json.loads(f.read_text()) for f in (work / "results" / FIRST).glob("run-*.json")]
    assert {run["outcome"] for run in saved} == {"error"}
    assert finding(work).observation == "inconclusive"


@pytest.mark.parametrize(
    ("name", "place", "left", "observation"),
    [
        ("name[old]", "", True, "inconclusive"),
        ("name[old]", "", False, "no_regression_observed"),
        ("name[old]", "[].", True, "inconclusive"),
        ("name[old]", "[].", False, "no_regression_observed"),
        ("old]", "", True, "inconclusive"),
        ("old", "", True, "inconclusive"),
        ("old", "[].", False, "no_regression_observed"),
    ],
)
def test_a_copy_of_a_key_with_brackets_in_its_name_is_a_doubt(
    tmp_path, docker, monkeypatch, name, place, left, observation
):
    """The app takes the field, or else the copy in "data", or else another key."""
    rules = tmp_path / "rules"
    rules.mkdir()
    rule = json.loads((RULES / "2026-03-10-pull-merge-commit-sha.json").read_text())
    body = {name: "a"}
    rule["matches"] = [rule["matches"][0] | {"field_path": place + name}]
    for example in ("positive_example", "near_miss"):
        rule[example]["body"] = [body] if place else body
    (rules / "rule.json").write_text(json.dumps(rule))
    first = "body[0]" if place else "body"
    app = (
        'V = "2026-03-10"\ndef sha(client):\n    body = client.get("/repos/a/b/pulls/4").json()\n'
        f"    first = {first}\n    data = first['data']\n"
        f"    return first.get({name!r}) or data.get({name!r}) or data['number']\n"
    )
    answer = f"{{{name!r}: 'a', 'data': {{{name if left else 'x'!r}: 'b', 'number': 4}}}}"
    test = (
        "import httpx\nfrom httpx import MockTransport\nfrom app import V, sha\ndef test_x():\n"
        f"    answer = {answer}\n"
        f"    fake = MockTransport(lambda _: httpx.Response(200, json={'[answer]' if place else 'answer'}))\n"
        '    sent = {"X-GitHub-Api-Version": V}\n'
        '    with httpx.Client(transport=fake, base_url="https://api.github.com", headers=sent) as c:\n'
        "        assert sha(c)\n"
    )
    work = tmp_path / "work"
    archive = project_archive(tmp_path, app, test)
    where = ["--rules", str(rules)]
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args, *where])
    assert cli.main(["approve", str(work), FIRST, "--reviewer", "A person", *where]) == audits.DONE
    run_here(tmp_path, monkeypatch)
    audit(work, *where, "--repeat", "1")
    saved = [json.loads(f.read_text()) for f in (work / "results" / FIRST).glob("run-*.json")]
    assert {run["outcome"] for run in saved} == {"passed"}
    assert {run["match_count"] for run in saved if run["arm"] != "original"} == {1}
    assert finding(work).observation == observation
    page = (work / "report.html").read_text()
    verdict = page.partition("Replay verdict: ")[2].partition("</p>")[0]
    assert ("Inconclusive" if left else "No problem seen") in verdict
    assert ("may still be in it: GET /repos/a/b/pulls/4" in page) == left


SECOND_FAKE_TEST = """import httpx
import pytest
from httpx import MockTransport
from app import V, both

# In two parts, so that the detector finds only the first fake.
FIELD = {"merge_commit" + "_sha": "b"}

def whole(request):
    return httpx.Response(200, json=FIELD)

class Own(httpx.BaseTransport):
    def handle_request(self, request):
        return whole(request)

class Child(MockTransport):
    def handle_request(self, request):
        return whole(request)

class Other(httpx.BaseTransport):
    def handle_request(self, request):
        return httpx.Response(200, json={"number": 5})

class Refuses(httpx.BaseTransport):
    def handle_request(self, request):
        return httpx.Response(404)

class Raises(httpx.BaseTransport):
    def handle_request(self, request):
        raise httpx.ConnectError("no such answer")

class Passes(httpx.BaseTransport):
    def handle_request(self, request):
        return MockTransport(whole).handle_request(request)

class Rebuilds(httpx.BaseTransport):
    def handle_request(self, request):
        return httpx.Response(200, content=MockTransport(whole).handle_request(request).content)

def site(environ, start_response):
    start_response("500 Internal Server Error", [])
    return [b""]

def client(transport, version=V, host="api.github.com"):
    sent = {"X-GitHub-Api-Version": version}
    return httpx.Client(transport=transport, base_url=f"https://{host}", headers=sent)

def test_x():
    fake = MockTransport(lambda _: httpx.Response(200, json={"merge_commit_sha": "a"}))
    with client(fake) as first, client(SECOND) as second:
        assert both(first, second)
"""
READS_BOTH = """
    first.get("/repos/a/b/pulls/4").json().get("merge_commit_sha")
    second.get("/repos/a/b/pulls/5").json().get("merge_commit_sha")
    return True
"""
NEEDS_SECOND = """
    first.get("/repos/a/b/pulls/4").json().get("merge_commit_sha")
    return second.get("/repos/a/b/pulls/5").json()["merge_commit_sha"]
"""
FALLS_BACK = """
    if "merge_commit_sha" not in first.get("/repos/a/b/pulls/4").json():
        try:
            second.get("/repos/a/b/commits/4")
        except httpx.ConnectError:
            pass
    return True
"""
BREAKS = """
    if "merge_commit_sha" not in first.get("/repos/a/b/pulls/4").json():
        second.get("/page").raise_for_status()
    return True
"""


@pytest.mark.parametrize(
    ("transport", "body", "observation", "said"),
    [
        ("Own()", NEEDS_SECOND, "inconclusive", LEFT),
        ("Child(whole)", NEEDS_SECOND, "inconclusive", LEFT),
        ("Refuses()", FALLS_BACK, "inconclusive", "refused: GET /repos/a/b/commits/4 (404)"),
        ("Raises()", FALLS_BACK, "inconclusive", "refused: GET /repos/a/b/commits/4 (error)"),
        ("Own(), '2022-11-28'", NEEDS_SECOND, "no_regression_observed", ""),
        ("Other()", READS_BOTH, "no_regression_observed", ""),
        ("Passes()", READS_BOTH, "no_regression_observed", ""),
        ("Rebuilds()", READS_BOTH, "no_regression_observed", ""),
        ("Passes()", NEEDS_SECOND, "replay_failed", ""),
        ("httpx.WSGITransport(site), host='app.invalid'", BREAKS, "replay_failed", ""),
    ],
    ids=[
        "own transport class",
        "child of MockTransport",
        "refuses the new request",
        "raises for the new request",
        "older version",
        "no field in it",
        "hands on a changed answer",
        "builds a new answer from a changed one",
        "hands on a changed answer that the app needs",
        "a page of the app itself breaks",
    ],
)
def test_an_answer_from_another_kind_of_fake_is_checked_too(
    tmp_path, docker, monkeypatch, transport, body, observation, said
):
    """The tool changes only HTTPX's own fake. A second fake with its own class was not seen at all,
    so the app still got the field and the result was "no problem seen"."""
    app = f'import httpx\nV = "2026-03-10"\ndef both(first, second):{body}'
    test = SECOND_FAKE_TEST.replace("SECOND", transport)
    work = tmp_path / "work"
    archive = project_archive(tmp_path, app, test)
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    failure = "500 Internal Server Error" if "site" in transport else "KeyError: 'merge_commit_sha'"
    fill(work, reviewed_failure=failure)
    assert approve(work) == audits.DONE
    run_here(tmp_path, monkeypatch)
    audit(work, "--repeat", "1")
    assert finding(work).observation == observation
    page = (work / "report.html").read_text()
    assert said in page
    assert ("No problem seen" in page) == (observation == "no_regression_observed")


def test_a_made_up_address_must_be_approved_and_is_named_in_the_report(tmp_path, docker):
    test = "from httpx import MockTransport\ndef test_x():\n    f({'merge_commit_sha': 'a'})\n"
    archive = project_archive(tmp_path, APP, test)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(work), *args])
    assert (
        json.loads((work / "cases" / FIRST / "draft.json").read_text())["api_host"]
        == "api.github.com"
    )
    approve(work)
    fill(work, api_host="github.invalid")
    assert audit(work) == audits.WAITING
    approve(work)
    audit(work)
    assert "made-up address, github.invalid" in (work / "report.html").read_text()


def test_a_result_from_older_helper_files_says_that_it_needs_a_new_replay(work, capsys):
    fill(work, route=ROUTE)
    approve(work)
    audit(work)
    assert audits.OUTDATED not in capsys.readouterr().out
    for file in (work / "results" / FIRST).glob("run-c*.json"):
        digests = json.loads(file.read_text())["input_digests"]
        edit(file, input_digests=digests | {"auditor_wrap.py": "0" * 64})
    before = (work / "results" / FIRST / "finding.json").read_bytes()
    audit(work)
    assert audits.OUTDATED in capsys.readouterr().out
    page = (work / "report.html").read_text()
    assert audits.OUTDATED in page.partition("Replay verdict: ")[2].partition("Human review")[0]
    assert (work / "results" / FIRST / "finding.json").read_bytes() == before
    audit(work, "--again")
    assert audits.OUTDATED not in (work / "report.html").read_text()


def sources(**files):
    named = {f"tests/{name}.py": text for name, text in files.items()}
    return Project([SourceFile(path, True, text) for path, text in named.items()], [])


@pytest.mark.parametrize(
    ("files", "line", "expected"),
    [
        (
            {
                "test_a": "def make():\n    return 1\ndef test_x():\n    make()\ndef test_y(): pass\n"
            },
            2,
            ["tests/test_a.py::test_x"],
        ),
        (
            {
                "test_a": "class T(unittest.TestCase):\n  def setUp(self):\n    1\n  def test_x(self): pass\n"
            },
            3,
            ["tests/test_a.py::T::test_x"],
        ),
        (
            {
                "conftest": "@fixture\ndef pull():\n    return 1\n",
                "test_a": "def test_x(pull): pass\ndef test_y(): pass\n",
            },
            3,
            ["tests/test_a.py::test_x"],
        ),
        (
            {
                "test_a": "class Fake:\n  def get(self):\n    return 1\n",
                "test_b": "from test_a import Fake\nclass Own(Fake): pass\ndef test_x(): Own()\n",
                "test_c": "def test_y(): Fake()\n",
            },
            3,
            ["tests/test_b.py::test_x"],
        ),
    ],
    ids=["helper", "setUp", "fixture in conftest", "imported base class"],
)
def test_tests_are_found_through_shared_helpers(files, line, expected):
    assert find_tests(sources(**files), f"tests/{next(iter(files))}.py", line) == expected


SHARED = """from httpx import MockTransport
class Fake:
    def get(self):
        return {'merge_commit_sha': 'a'}
"""
OTHER_FILE = """from test_app import Fake
class Recording(Fake): pass
def test_shared(): Recording()
def test_unrelated(): pass
"""


@pytest.fixture
def shared(tmp_path, docker):
    """The fake answer sits in one test file, and a test in another file uses it."""
    archive = project_archive(tmp_path, APP, SHARED, **{"tests/test_other.py": OTHER_FILE})
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    cli.main(["audit", str(tmp_path / "work"), *args])
    return tmp_path / "work"


def test_an_unrelated_test_from_another_file_is_refused(shared, capsys):
    fill(shared, test_id="tests/test_other.py::test_unrelated")
    assert approve(shared) == audits.FAILED
    error = capsys.readouterr().err
    assert "nothing in the code connects this test" in error
    assert "That does not prove that the test never uses it" in error
    assert "It cannot follow" not in error


def test_a_refusal_names_what_the_tool_cannot_follow(tmp_path, capsys):
    """The test does use the fake, but the tool cannot see it. So it must not say that it does not."""
    handed_on = "import test_app\ndef test_it():\n    use(test_app)\ndef use(kit): kit.Fake()\n"
    archive = project_archive(tmp_path, APP, SHARED, **{"tests/test_other.py": handed_on})
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(archive)]
    work = tmp_path / "work"
    cli.main(["audit", str(work), *args])
    fill(work, test_id="tests/test_other.py::test_it")
    assert approve(work) == audits.FAILED
    error = capsys.readouterr().err
    assert "It cannot follow the module test_app, which tests/test_other.py hands on" in error
    assert "That does not prove" in error
    assert not (work / "cases" / FIRST / "approval.json").exists()


def test_a_shared_fake_shows_how_the_test_gets_it(shared):
    fill(shared, test_id="tests/test_other.py::test_shared")
    assert approve(shared) == audits.DONE
    audit(shared)
    assert [item.claim for item in finding(shared).evidence] == [
        "The test that ran: tests/test_other.py::test_shared",
        "Recording uses Fake.get from tests/test_app.py",
        "test_shared uses Recording",
    ]
    page = (shared / "report.html").read_text()
    assert "The test takes it from this shared file" in page
    assert "Test that ran: <code>tests/test_other.py::test_shared</code>" in page
    assert "Not recorded" not in page


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a-1-py3-none-any.whl", True),
        ("a-1-cp314-cp314-manylinux_2_28_x86_64.whl", True),
        ("a-1-cp314-cp314-win_amd64.whl", False),
        ("a-1-cp314-cp314-manylinux_2_28_aarch64.whl", False),
    ],
)
def test_linux_wheels(name, expected):
    assert linux_wheel(name) is expected


@pytest.mark.parametrize("folder", sorted(SAVED.glob("*/audit.json")), ids=lambda f: f.parent.name)
def test_saved_audits_have_valid_approvals(folder):
    work = Workspace(folder.parent, RULES)
    record: Audit = work.audit()
    rules = {rule.id: rule for rule in load_rules(RULES)}
    for candidate in work.candidates():
        draft = work.draft(candidate.id)
        assert is_about(draft, candidate)
        file = work.approval_file(candidate.id)
        if file.exists():
            approval = Approval.model_validate_json(file.read_bytes())
            assert approval.draft_sha256 == cases.sha256(work.draft_file(candidate.id))
            assert approval.source_sha256 == record.source.sha256
            assert build_case(draft, record.source, rules[candidate.rule_id])
            # The packages that really ran are the ones that were approved.
            if draft.requirements:
                packages = cases.sha256(folder.parent / "cases" / draft.requirements)
                assert approval.requirements_sha256 == packages
                runs = list((RAN / folder.parent.name / candidate.id).glob("run-*.json"))
                assert len(runs) == 9
                for run in runs:
                    digests = load_record(run.read_bytes()).input_digests
                    assert digests["requirements.txt"] == packages


def test_a_candidate_without_its_fake_answer_line_is_one_sentence(work, capsys):
    file = work / "candidates" / f"{FIRST}.json"
    saved = json.loads(file.read_text())
    saved["locations"] = [spot for spot in saved["locations"] if spot["role"] != "mock"]
    file.write_text(json.dumps(saved))
    fill(work, route=ROUTE)
    assert approve(work) == audits.FAILED
    assert f"{FIRST}: the candidate names no mock line" in capsys.readouterr().err


def test_a_copy_of_one_candidate_does_not_copy_the_others(work):
    """Copying every candidate for each one made the time grow with the square of their number."""
    assert len(list((work / "candidates").glob("*.json"))) == 3
    with Workspace(work, RULES).frozen(FIRST) as fixed:
        assert [file.stem for file in (fixed.folder / "candidates").iterdir()] == [FIRST]


@pytest.mark.parametrize("name", ["../audit", "no-such-candidate"])
def test_a_name_that_is_no_candidate_is_refused(work, capsys, name):
    capsys.readouterr()
    assert approve(work, name) == audits.FAILED
    assert f"no candidate {name}" in capsys.readouterr().err
