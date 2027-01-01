"""Checks on evaluation/score_detection.py. Made-up data only: no held-out project is used."""

import importlib.util
import json
import platform
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "score_detection", ROOT / "evaluation" / "score_detection.py"
)
scoring = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scoring)

RULES = scoring.detector.load_rules(ROOT / "rules" / "github")
FIXTURES = ROOT / "tests" / "fixtures" / "discover"


def seen(detector: bool, baseline: bool, right: bool = False) -> dict:
    return {
        "detector": detector,
        "baseline": baseline,
        "detector_right_file": detector and right,
        "baseline_right_file": baseline and right,
    }


def row(label: str, merge: dict, rate: dict | None = None) -> dict:
    return {
        "label": label,
        "files_skipped": 0,
        "merge_commit_sha": merge,
        "rate": rate or seen(False, False),
    }


ROWS = [
    row("confirmed", seen(True, True, right=True)),
    row("confirmed", seen(False, True, right=True)),
    row("lead", seen(True, True, right=False)),
    row("harmless", seen(False, True), rate=seen(False, True)),
    row("harmless", seen(True, True)),
]


def test_score_counts_precision_recall_leads_and_rate_apart():
    counts = scoring.score(ROWS)
    assert counts["detector"] == {
        "alerts": 2,
        "correct_alerts": 1,
        "confirmed_found": 1,
        "confirmed": 2,
        "leads_flagged": 1,
        "leads": 1,
        "right_fake_file": 1,
        "alerts_on_confirmed_and_leads": 2,
        "rate_false_alerts": 0,
        "projects": 5,
    }
    assert counts["baseline"]["alerts"] == 4
    assert counts["baseline"]["correct_alerts"] == 2
    assert counts["baseline"]["rate_false_alerts"] == 1


def test_a_lead_alert_is_never_counted_as_correct_or_as_a_false_alert():
    counts = scoring.score([row("lead", seen(True, True))])
    assert counts["detector"]["alerts"] == counts["detector"]["correct_alerts"] == 0
    assert counts["detector"]["leads_flagged"] == 1


def test_the_public_table_has_counts_and_no_project_names():
    context = {"detector_commit": "a" * 40, "python": "3.14.4", "commit": "b" * 40, "date": "x"}
    text = scoring.markdown(scoring.score(ROWS), ROWS, context)
    assert "| Recall: confirmed cases found | 2 of 2 | 1 of 2 |" in text
    assert "github.com" not in text


def test_observe_reads_a_made_up_positive_project():
    project = {
        "repository": "https://github.com/example/positive",
        "commit": "0" * 40,
        "fake_file": "tests/test_client.py",
    }
    result = scoring.observe(FIXTURES / "positive", project, RULES)
    assert result["merge_commit_sha"]["detector"] is True
    assert result["merge_commit_sha"]["detector_right_file"] is True
    assert result["rate"]["detector"] is False


def labels(python: str = "0", digest: str = "0", projects: list | None = None) -> dict:
    frozen = {"python": python, "detector_py_sha256": digest, "detector_commit": "HEAD"}
    return {"scored_with": frozen, "projects": projects or []}


def good_labels(projects: list | None = None) -> dict:
    return labels(platform.python_version(), scoring.file_sha256(scoring.DETECTOR), projects)


def check(tmp_path, data, labels_path=None, private_out=None, cache=None):
    return scoring.preflight(
        data,
        labels_path or tmp_path / "labels.json",
        private_out or tmp_path / "out.json",
        cache or tmp_path / "cache",
    )


@pytest.mark.parametrize("where", ["labels_path", "private_out", "cache"])
def test_preflight_refuses_private_files_inside_the_repository(tmp_path, where):
    problems = check(tmp_path, good_labels(), **{where: ROOT / "inside"})
    assert any("outside the repository" in p for p in problems)


def test_preflight_refuses_a_cache_that_is_not_empty(tmp_path):
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "left-over").write_text("x")
    assert any("empty folder" in p for p in check(tmp_path, good_labels()))


def test_preflight_refuses_another_python_or_another_detector(tmp_path):
    problems = check(tmp_path, labels("0.0.0", "0" * 64))
    assert any(p.startswith("Python is") for p in problems)
    assert "detector.py is not the frozen file" in problems


def test_preflight_refuses_a_detector_imported_from_elsewhere(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring.detector, "__file__", "/elsewhere/detector.py")
    assert any("imported detector" in p for p in check(tmp_path, good_labels()))


def test_preflight_refuses_a_changed_detector_or_rules(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring, "unchanged_since", lambda commit: False)
    problems = check(tmp_path, good_labels())
    assert "the detector or the rules changed since the frozen commit" in problems


def test_preflight_refuses_a_second_run(tmp_path, monkeypatch):
    done = tmp_path / "detection.md"
    done.write_text("already scored")
    monkeypatch.setattr(scoring, "PUBLIC", done)
    assert any("already run once" in p for p in check(tmp_path, good_labels()))


def test_preflight_refuses_unknown_labels_and_missing_digests(tmp_path):
    projects = [{"label": "confirmd", "archive_sha256": "a" * 64}, {"label": "lead"}]
    problems = check(tmp_path, good_labels(projects))
    assert "unknown labels: ['confirmd']" in problems
    assert "every project needs an archive_sha256" in problems


def test_preflight_accepts_the_frozen_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(scoring, "unchanged_since", lambda commit: True)
    monkeypatch.setattr(scoring, "PUBLIC", tmp_path / "not-yet-scored.md")
    projects = [{"label": "harmless", "archive_sha256": "a" * 64}]
    assert check(tmp_path, good_labels(projects)) == []


def test_an_untracked_file_counts_as_a_change(monkeypatch):
    folder = ROOT / "tests" / "zz-untracked-check"
    monkeypatch.setattr(scoring, "WATCHED", ("tests/zz-untracked-check",))
    folder.mkdir()
    try:
        (folder / "extra.json").write_text("{}")
        assert scoring.unchanged_since("HEAD") is False
    finally:
        shutil.rmtree(folder)


def test_main_refuses_before_downloading_anything(tmp_path, capsys):
    path = tmp_path / "labels.json"
    path.write_text(json.dumps(labels("0.0.0", "0" * 64)))
    assert scoring.main(["--labels", str(path), "--cache", str(tmp_path / "cache")]) == 2
    assert "refused: Python is" in capsys.readouterr().err
    assert not (tmp_path / "cache").exists()


def test_the_real_scoring_has_run_and_cannot_run_again(tmp_path):
    assert scoring.PUBLIC.exists()
    assert any("already run once" in p for p in check(tmp_path, good_labels()))
