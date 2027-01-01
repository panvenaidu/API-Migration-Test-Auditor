import hashlib
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("has_alert", ROOT / "evaluation" / "has_alert.py")
has_alert = importlib.util.module_from_spec(spec)
spec.loader.exec_module(has_alert)

ASKS = 'HEADERS = {"X-GitHub-Api-Version": "2026-03-10"}\n'
READS = 'def sha(get):\n    return get("/repos/o/r/pulls/1")["merge_commit_sha"]\n'


@pytest.fixture
def project(tmp_path):
    def write(app: dict[str, str]) -> Path:
        for name, text in {**app, "tests/test_a.py": 'P = {"merge_commit_sha": 1}\n'}.items():
            file = tmp_path / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text)
        return tmp_path

    return write


@pytest.fixture(autouse=True)
def this_python(monkeypatch):
    """The third test has run and the detector went on, so these tests accept today's file."""
    monkeypatch.setattr(has_alert, "PYTHON", has_alert.platform.python_version())
    detector_file = "src/auditor/discover/detector.py"
    now = hashlib.sha256((ROOT / detector_file).read_bytes()).hexdigest()
    monkeypatch.setitem(has_alert.FROZEN, detector_file, now)


def test_a_newer_detector_is_refused(project, monkeypatch, capsys):
    """The third test is over. Its script must not give a result for another detector."""
    monkeypatch.undo()
    monkeypatch.setattr(has_alert, "PYTHON", has_alert.platform.python_version())
    assert has_alert.main([str(project({"app/a.py": ASKS + READS}))]) == 2
    printed = capsys.readouterr()
    assert "src/auditor/discover/detector.py is not the frozen file" in printed.err
    assert printed.out == ""


@pytest.mark.parametrize(
    "app",
    [
        pytest.param({"app/a.py": ASKS + READS}, id="likely"),
        pytest.param({"tools/board.py": ASKS, "app/a.py": READS}, id="less likely"),
    ],
)
def test_both_groups_look_the_same(project, capsys, app):
    """Whoever labels a case must not learn which group it is in."""
    assert has_alert.main([str(project(app))]) == 0
    assert capsys.readouterr().out == "merge_commit_sha: yes\nassignee: no\n"


def test_no_alert(project, capsys):
    assert has_alert.main([str(project({"app/a.py": READS}))]) == 0
    assert capsys.readouterr().out == "merge_commit_sha: no\nassignee: no\n"


def test_a_changed_file_another_python_or_no_folder_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(has_alert.FROZEN, has_alert.RULES["assignee"], "0" * 64)
    monkeypatch.setattr(has_alert, "PYTHON", "3.0.0")
    assert has_alert.main([str(tmp_path / "none")]) == 2
    printed = capsys.readouterr()
    assert printed.err.count("refused:") == 3
    assert printed.out == ""


def test_a_detector_from_another_copy_is_refused(project, tmp_path, monkeypatch, capsys):
    """The files here can be the frozen ones while Python imported an old, installed copy."""
    monkeypatch.setattr(has_alert.detector, "__file__", str(tmp_path / "old" / "detector.py"))
    assert has_alert.main([str(project({"app/a.py": ASKS + READS}))]) == 2
    printed = capsys.readouterr()
    assert "the imported detector is not this repository's" in printed.err
    assert printed.out == ""
