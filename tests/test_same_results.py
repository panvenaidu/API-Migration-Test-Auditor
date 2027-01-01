import importlib.util
import json
import re
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SAVED = ROOT / "evaluation/results/audit/croft-broken"
spec = importlib.util.spec_from_file_location("same_results", ROOT / "evaluation/same_results.py")
same = importlib.util.module_from_spec(spec)
spec.loader.exec_module(same)


@pytest.fixture
def new(tmp_path):
    return Path(shutil.copytree(SAVED, tmp_path / "new"))


def edit(folder, name, change):
    (file,) = folder.rglob(name)
    data = json.loads(file.read_text())
    change(data)
    file.write_text(json.dumps(data))


def test_the_same_records_pass(new, capsys):
    assert same.main([str(SAVED), str(new)]) == 0
    assert "all 10 records are the same" in capsys.readouterr().out


def test_time_and_explaining_words_may_differ(new, capsys):
    edit(new, "run-change-1.json", lambda run: run.update(duration_seconds=99.5))
    edit(new, "finding.json", lambda finding: finding.update(limits=["In other words."]))
    assert same.main([str(SAVED), str(new)]) == 0
    out = capsys.readouterr().out
    assert out.count("note:") == out.count("worded differently") == 1


@pytest.mark.parametrize(
    ("project", "helper"),
    [("croft-broken", "auditor_wrap.py"), ("ogayn", "auditor_http_answers.py")],
)
def test_a_change_in_our_own_helper_is_only_mentioned(tmp_path, capsys, project, helper):
    before = SAVED.with_name(project)
    new = shutil.copytree(before, tmp_path / "new")
    edit(new, "run-change-1.json", lambda run: run["input_digests"].update({helper: "0" * 64}))
    assert same.main([str(before), str(new)]) == 0
    assert f"note: another {helper} went in" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("name", "change", "message"),
    [
        ("finding.json", lambda f: f.update(observation="inconclusive"), "observation was"),
        ("finding.json", lambda f: f.update(evidence=[]), "evidence was"),
        ("run-change-2.json", lambda r: r.update(outcome="passed"), "outcome was 'failed'"),
        ("run-change-2.json", lambda r: r.update(match_count=7), "is now 7"),
        ("run-change-2.json", lambda r: r.update(detail="other"), "detail was"),
        (
            "run-original-1.json",
            lambda r: r["input_digests"].update(image="0" * 64),
            "another image",
        ),
        (
            "run-change-1.json",
            lambda r: r["input_digests"].pop("auditor_wrap.py"),
            "another auditor_wrap.py",
        ),
        ("run-original-1.json", lambda r: r.update(id="unknown"), "unknown: not saved"),
        ("run-original-1.json", lambda r: r.update(id="unknown"), "did not give it"),
    ],
)
def test_any_other_difference_fails(new, capsys, name, change, message):
    edit(new, name, change)
    assert same.main([str(SAVED), str(new)]) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("made", [False, True], ids=["missing", "empty"])
def test_nothing_to_compare_fails_unless_it_is_expected(new, tmp_path, capsys, made):
    nothing = tmp_path / "nothing"
    if made:
        nothing.mkdir()
    saved, new, nothing = str(SAVED), str(new), str(nothing)
    for pair in ([saved, nothing], [nothing, new], [nothing, nothing]):
        assert same.main(pair) == 1
        assert f"{nothing}: has no results" in capsys.readouterr().err

    expected = "--nothing-to-replay"
    for pair in ([saved, nothing], [nothing, new], [saved, new]):
        assert same.main([*pair, expected]) == 1
        assert "has results, but nothing should be replayed" in capsys.readouterr().err
    assert same.main([nothing, nothing, expected]) == 0


WORKFLOW = (ROOT / ".github/workflows/replay.yml").read_text()


def listed(name):
    """The entries of one list in the workflow."""
    found = re.search(rf"^( +){name}:\n((?:\1  - .+\n)+)", WORKFLOW, re.MULTILINE)
    return {line.strip().removeprefix("- ") for line in found[2].splitlines()}


def saved(kind):
    return {folder.name for folder in (ROOT / "evaluation/results" / kind).glob("*/")}


def test_the_workflow_compares_every_project_it_replays():
    assert listed("case") == saved("replay")
    assert listed("project") == saved("audit") | {"croft-fixed"}
    assert "croft-fixed" not in saved("audit")
    # Only that one project may have nothing to replay, and then exit code 3 is a failure too.
    assert WORKFLOW.count("--nothing-to-replay") == 1
    step = WORKFLOW.split("- name: The fixed croft has nothing to replay\n")[1].split("- uses:")[0]
    assert "if: matrix.project == 'croft-fixed'" in step
    assert "--nothing-to-replay" in step and "|| [ $? -eq 3 ]" not in step


def test_everything_that_can_change_a_replay_or_the_comparison_starts_the_workflow():
    assert listed("paths") >= {
        "cases/**",
        "rules/**",
        "src/auditor/**",
        "evaluation/audits/**",
        "evaluation/results/audit/**",
        "evaluation/results/replay/**",
        "evaluation/same_results.py",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/replay.yml",
    }
