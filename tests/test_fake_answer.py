"""Check the wrapper on made-up tests. Uses no containers and no third-party code."""

import subprocess
import sys
from pathlib import Path

import pytest

from auditor.replay import fake_answer
from auditor.replay.container import Execution
from auditor.replay.runner import LOAD_WRAPPER, MATCH, outcome

FIELD = "merge_commit_sha"
FOLDER = Path(fake_answer.__file__).parent
ROUTE = "/repos/{owner}/{repo}/pulls/{pull_number}"


def run(tmp_path, source, line, mode):
    """Wrap a test file, run it with pytest as the container does, and return the result."""
    file = tmp_path / "test_made_up.py"
    file.write_text(fake_answer.wrap(source, line, FIELD), encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "-qs"]
        + [*LOAD_WRAPPER, str(file)],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PYTHONPATH": str(FOLDER),
            "AUDITOR_MODE": mode,
            "AUDITOR_FIELD": FIELD,
            "AUDITOR_VERSION": "2026-03-10",
            "AUDITOR_ROUTE": ROUTE,
        },
    )
    return Execution(done.returncode, done.stdout, 0.1)


SILENT = """
def app(pull):
    return "shipped" if pull.get("merge_commit_sha") == "abc" else "ignored"

def test_app():
    pull = {"number": 4, "merge_commit_sha": "abc"}
    assert app(pull) == "shipped"
"""


def test_control_passes_and_change_fails_with_one_match_each(tmp_path):
    control = run(tmp_path, SILENT, 6, "control")
    change = run(tmp_path, SILENT, 6, "omit")
    assert (outcome(control), len(MATCH.findall(control.output))) == ("passed", 1)
    assert (outcome(change), len(MATCH.findall(change.output))) == ("failed", 1)
    assert "'ignored' == 'shipped'" in change.output


def test_an_app_that_does_not_need_the_field_still_passes(tmp_path):
    tolerant = SILENT.replace('pull.get("merge_commit_sha") == "abc"', 'pull["number"] == 4')
    change = run(tmp_path, tolerant, 6, "omit")
    assert (outcome(change), len(MATCH.findall(change.output))) == ("passed", 1)


def test_matches_are_counted_when_the_test_redirects_its_output(tmp_path):
    source = """
import io, contextlib

def test_app():
    with contextlib.redirect_stdout(io.StringIO()) as out:
        pull = {"merge_commit_sha": "abc"}
        print(pull["merge_commit_sha"])
    assert out.getvalue() == "abc\\n"
"""
    control = run(tmp_path, source, 6, "control")
    assert (outcome(control), len(MATCH.findall(control.output))) == ("passed", 1)


def test_a_test_that_empties_the_environment_still_works(tmp_path):
    source = """
import os
from unittest.mock import patch

def test_app():
    with patch.dict(os.environ, {}, clear=True):
        pull = {"merge_commit_sha": "abc"}
    assert pull["merge_commit_sha"] == "abc"
"""
    control = run(tmp_path, source, 7, "control")
    change = run(tmp_path, source, 7, "omit")
    assert (outcome(control), len(MATCH.findall(control.output))) == ("passed", 1)
    assert (outcome(change), len(MATCH.findall(change.output))) == ("failed", 1)
    assert "KeyError: 'merge_commit_sha'" in change.output


def test_an_answer_that_is_never_used_has_no_matches(tmp_path):
    source = """
def answer():
    return {"merge_commit_sha": "abc"}

def test_app():
    pass
"""
    control = run(tmp_path, source, 3, "control")
    assert (outcome(control), MATCH.findall(control.output)) == ("passed", [])


@pytest.mark.parametrize(
    ("source", "line", "expected"),
    [
        ("a = {'merge_commit_sha': 1}\n", 1, "a = W({'merge_commit_sha': 1})\n"),
        ("a = dict(merge_commit_sha=1)\n", 1, "a = W(dict(merge_commit_sha=1))\n"),
        # Only the inner dictionary is wrapped, so later overrides in the test still apply.
        (
            "a = dict({'merge_commit_sha': 1}, **b)\n",
            1,
            "a = dict(W({'merge_commit_sha': 1}), **b)\n",
        ),
        ("a = {\n  'merge_commit_sha': 1,\n}\n", 2, "a = W({\n  'merge_commit_sha': 1,\n})\n"),
        ("a = 'é', {'merge_commit_sha': 'é'}\n", 1, "a = 'é', W({'merge_commit_sha': 'é'})\n"),
        (
            "a = [{'merge_commit_sha': 1}, {'b': 2}]\n",
            1,
            "a = [W({'merge_commit_sha': 1}), {'b': 2}]\n",
        ),
    ],
)
def test_wrap(source, line, expected):
    wrapped = fake_answer.wrap(source, line, FIELD)
    assert wrapped == expected.replace("W(", '__import__("auditor_wrap").answer(')
    assert wrapped.count("\n") == source.count("\n")


@pytest.mark.parametrize(
    ("source", "line"),
    [
        ("a = {'merge_commit_sha': 1}\n", 2),
        ("a = {'other': 1}\n", 1),
        ("a = b['merge_commit_sha']\n", 1),
        ("a = [{'merge_commit_sha': 1}, {'merge_commit_sha': 2}]\n", 1),
    ],
    ids=["wrong line", "other field", "a read", "two on one line"],
)
def test_wrap_refuses_anything_but_one_reviewed_dictionary(source, line):
    with pytest.raises(ValueError, match="expected one dictionary"):
        fake_answer.wrap(source, line, FIELD)
