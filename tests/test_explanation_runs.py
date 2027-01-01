"""Check the rules around an evaluation run. Nothing is downloaded and no model is asked."""

import importlib.util
import json
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / "evaluation/explanations/run.py"


@pytest.fixture
def run(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("explanations_run", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "FOLDER", tmp_path)
    monkeypatch.setattr(module, "cases", lambda which: {})
    monkeypatch.setattr(module.local_model, "settings", lambda: {"model": "made up"})
    return module


def made_by(run, monkeypatch, changed):
    found = {"sha": "a" * 40, "uncommitted_changes": changed}
    monkeypatch.setattr(run, "commit", lambda: found)
    return found


@pytest.mark.parametrize("method", ["template", "model"])
def test_a_test_run_with_uncommitted_changes_is_refused(run, monkeypatch, tmp_path, capsys, method):
    made_by(run, monkeypatch, True)
    assert run.main([method, "--set", "test"]) == 1
    assert "Commit every change first" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(("which", "changed"), [("test", False), ("practice", True)])
def test_the_saved_result_names_its_commit(run, monkeypatch, tmp_path, which, changed):
    found = made_by(run, monkeypatch, changed)
    assert run.main(["model", "--set", which]) == 0
    saved = json.loads((tmp_path / f"{which}-model.json").read_text(encoding="utf-8"))
    assert saved["commit"] == found


@pytest.mark.parametrize("method", ["template", "model"])
def test_the_test_set_runs_only_once(run, monkeypatch, tmp_path, capsys, method):
    made_by(run, monkeypatch, False)
    monkeypatch.setattr(run, "cases", lambda which: pytest.fail("no case may be read"))
    saved = tmp_path / f"test-{method}.json"
    saved.write_text("{}", encoding="utf-8")
    assert run.main([method, "--set", "test"]) == 1
    assert "runs once" in capsys.readouterr().err
    assert saved.read_text(encoding="utf-8") == "{}"


@pytest.mark.parametrize("method", ["template", "model"])
def test_a_second_run_reads_no_case_while_the_first_is_busy(
    run, monkeypatch, tmp_path, capsys, method
):
    made_by(run, monkeypatch, False)
    read = []

    def cases(which):
        read.append(which)
        # The first run holds the attempt and has no result yet. Now a second one starts.
        assert run.main([method, "--set", "test"]) == 1
        return {}

    monkeypatch.setattr(run, "cases", cases)
    assert run.main([method, "--set", "test"]) == 0
    assert read == ["test"]
    assert "was already started" in capsys.readouterr().err
    assert (tmp_path / f"test-{method}.json").exists()


@pytest.mark.parametrize("method", ["template", "model"])
@pytest.mark.parametrize("stop", [RuntimeError, KeyboardInterrupt, SystemExit])
def test_a_run_that_failed_cannot_be_tried_again(run, monkeypatch, tmp_path, capsys, method, stop):
    found = made_by(run, monkeypatch, False)
    read = []

    def cases(which):
        read.append(which)
        raise stop

    monkeypatch.setattr(run, "cases", cases)
    with pytest.raises(stop):
        run.main([method, "--set", "test"])
    assert run.main([method, "--set", "test"]) == 1
    assert read == ["test"]
    assert "was already started" in capsys.readouterr().err
    left = tmp_path / f"test-{method}.started"
    assert list(tmp_path.iterdir()) == [left]
    assert json.loads(left.read_text(encoding="utf-8")) == found


def test_each_method_has_its_own_attempt(run, monkeypatch, tmp_path):
    made_by(run, monkeypatch, False)
    assert run.main(["template", "--set", "test"]) == 0
    assert run.main(["model", "--set", "test"]) == 0


def test_a_missing_model_does_not_use_up_the_attempt(run, monkeypatch, tmp_path):
    made_by(run, monkeypatch, False)

    def settings():
        raise SystemExit("no model")

    monkeypatch.setattr(run.local_model, "settings", settings)
    with pytest.raises(SystemExit):
        run.main(["model", "--set", "test"])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("method", ["template", "model"])
def test_a_test_result_that_appears_during_the_run_is_kept(
    run, monkeypatch, tmp_path, capsys, method
):
    made_by(run, monkeypatch, False)
    saved = tmp_path / f"test-{method}.json"

    def cases(_):
        saved.write_text("first", encoding="utf-8")
        return {}

    monkeypatch.setattr(run, "cases", cases)
    assert run.main([method, "--set", "test"]) == 1
    assert "appeared during this run" in capsys.readouterr().err
    assert saved.read_text(encoding="utf-8") == "first"


@pytest.mark.parametrize("method", ["template", "model"])
def test_practice_may_run_again(run, monkeypatch, tmp_path, method):
    made_by(run, monkeypatch, False)
    for _ in range(2):
        assert run.main([method, "--set", "practice"]) == 0
    assert list(tmp_path.iterdir()) == [tmp_path / f"practice-{method}.json"]


def test_the_commit_is_read_from_git(run):
    found = run.commit()
    assert len(found["sha"]) == 40
    assert isinstance(found["uncommitted_changes"], bool)
