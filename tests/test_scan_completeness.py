"""A scan that did not read every file says so: on screen, in its files and in the exit code."""

import io
import json
import os
import subprocess
import sys
import tarfile

import pytest

from auditor import cli
from auditor.discover import detector
from auditor.records import load_record

REPOSITORY, COMMIT = "https://github.com/fixture/shipper", "1" * 40
BAD = b"def broken(:\n"


def discover(project, out, *extra):
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--out", str(out)]
    return cli.main(["discover", str(project), *args, *extra])


def audit(tmp_path, files):
    project = tmp_path / "project"
    project.mkdir()
    for name, content in files.items():
        (project / name).write_bytes(content)
    with tarfile.open(tmp_path / "a.tar.gz", "w:gz") as tar:
        tar.add(project, "shipper")
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(tmp_path / "a.tar.gz")]
    return work, cli.main(["audit", str(work), *args])


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "app.py").write_text("x = 1\n")
    return folder


def test_one_unreadable_file_makes_discover_incomplete(tmp_path, project, capsys):
    (project / "app.py").write_bytes(BAD)
    summary = tmp_path / "scan.json"
    assert discover(project, tmp_path / "out", "--summary", str(summary)) == detector.INCOMPLETE
    assert "incomplete scan: 1 of 1 files could not be read" in capsys.readouterr().out
    scan = json.loads(summary.read_text())
    assert (scan["complete"], scan["files_read"], scan["files_skipped"]) == (False, 0, 1)
    assert scan["skipped"][0].startswith("Skipped app.py: ")


def test_a_complete_scan_ends_as_before(tmp_path, project, capsys):
    summary = tmp_path / "scan.json"
    assert discover(project, tmp_path / "out", "--summary", str(summary)) == 0
    assert "incomplete" not in capsys.readouterr().out
    assert json.loads(summary.read_text())["complete"] is True


@pytest.mark.parametrize("inside", ["scan.json", "deeper/scan.json"])
def test_the_summary_may_not_stand_among_the_records(tmp_path, project, inside):
    out = tmp_path / "out"
    assert discover(project, out, "--summary", str(out / inside)) == 2
    assert not out.exists()


def test_a_folder_that_cannot_be_listed_is_named(tmp_path, project, monkeypatch):
    (project / "locked").mkdir()
    listing = os.scandir

    def scandir(path="."):
        if str(path).endswith("locked"):
            raise PermissionError(13, "Permission denied", str(path))
        return listing(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert detector.read_project(project).skipped == [
        "Skipped locked/: the folder could not be listed."
    ]


def test_a_linked_folder_outside_the_project_is_named(tmp_path, project):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared/test_mock.py").write_text("x = 1\n")
    (project / "tests").symlink_to(tmp_path / "shared")
    (project / "inside").mkdir()
    (project / "again").symlink_to("inside")
    assert detector.read_project(project).skipped == [
        "Skipped tests/: it is a link to a folder that is not read."
    ]


def test_names_cannot_command_the_terminal(tmp_path, project, capsys):
    (project / "a\x1b[2J\nb.py").write_bytes(BAD)
    assert discover(project, tmp_path / "out") == detector.INCOMPLETE
    said = capsys.readouterr().out
    assert "\x1b" not in said
    assert "a\\x1b[2J\\nb.py" in said


def test_a_long_list_is_cut_on_screen_only(tmp_path, project, capsys):
    for number in range(detector.LISTED + 5):
        (project / f"bad{number:02}.py").write_bytes(BAD)
    summary = tmp_path / "scan.json"
    discover(project, tmp_path / "out", "--summary", str(summary))
    assert "  and 5 more" in capsys.readouterr().out
    assert len(json.loads(summary.read_text())["skipped"]) == detector.LISTED + 5


def test_an_audit_of_one_unreadable_file_does_not_end_with_zero(tmp_path, capsys):
    work, code = audit(tmp_path, {"app.py": BAD})
    assert code == detector.INCOMPLETE
    said = capsys.readouterr().out
    assert "in the files that were read" in said
    assert "incomplete scan: 1 of 1 files" in said
    assert "Skipped app.py" in said
    assert json.loads((work / "scan.json").read_text())["complete"] is False
    page = (work / "report.html").read_text()
    assert "Incomplete scan" in page
    assert "Skipped app.py" in page
    # The next run reads the same from the folder.
    assert cli.main(["audit", str(work)]) == detector.INCOMPLETE
    assert "Skipped app.py" in capsys.readouterr().out


def test_an_audit_made_before_the_names_were_kept_still_counts_them(tmp_path, capsys):
    work, _ = audit(tmp_path, {"app.py": BAD})
    (work / "scan.json").unlink()
    capsys.readouterr()
    assert cli.main(["audit", str(work)]) == detector.INCOMPLETE
    assert "incomplete scan: 1 of 1 files" in capsys.readouterr().out


def test_a_complete_audit_ends_with_zero(tmp_path, capsys):
    work, code = audit(tmp_path, {"app.py": b"x = 1\n"})
    assert code == 0
    assert "Incomplete" not in (work / "report.html").read_text()
    assert list(map(str, work.glob("candidates/*.json"))) == []


def test_the_candidates_are_still_records(tmp_path, project):
    out = tmp_path / "out"
    (project / "bad.py").write_bytes(BAD)
    (project / "app.py").write_text(
        'V = "2026-03-10"\nU = "/repos/o/r/pulls/1"\nx = data["merge_commit_sha"]\n'
    )
    (project / "test_app.py").write_text('def test_a():\n    f = {"merge_commit_sha": "a"}\n')
    assert discover(project, out) == detector.INCOMPLETE
    [record] = [load_record(file.read_bytes()) for file in out.glob("*.json")]
    assert "Skipped bad.py: " in record.coverage_gaps[1]
    assert cli.main(["check", str(out)]) == 0


def test_records_are_written_as_utf_8_on_every_computer(tmp_path, project):
    """Without a named encoding, Python takes the computer's own, and later reads fail."""
    (project / "app.py").write_text(
        'V = "2026-03-10"\nU = "/repos/o/r/pulls/1"\nx = data["merge_commit_sha"]\n'
    )
    (project / "test_app.py").write_text(
        'def test_é():\n    f = {"merge_commit_sha": "a"}\n', encoding="utf-8"
    )
    command = [sys.executable, "-X", "warn_default_encoding", "-W", "error::EncodingWarning"]
    command += ["-c", "import sys; from auditor import cli; sys.exit(cli.main(sys.argv[1:]))"]
    command += ["discover", str(project), "--repository", REPOSITORY, "--commit", COMMIT]
    done = subprocess.run(
        [*command, "--out", str(tmp_path / "out")], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    [record] = (tmp_path / "out").iterdir()
    assert "test_é" in record.read_bytes().decode("utf-8")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs named pipes")
def test_a_named_pipe_is_skipped_and_not_waited_for(tmp_path, project):
    os.mkfifo(project / "pipe.py")
    assert detector.read_project(project).skipped == ["Skipped pipe.py: it is not a regular file."]


def linked_audit(tmp_path, files, links):
    with tarfile.open(tmp_path / "a.tar.gz", "w:gz") as tar:
        for name, content in files.items():
            entry = tarfile.TarInfo(f"shipper/{name}")
            entry.size = len(content)
            tar.addfile(entry, io.BytesIO(content))
        for name, target in links.items():
            entry = tarfile.TarInfo(f"shipper/{name}")
            entry.type, entry.linkname = tarfile.SYMTYPE, target
            tar.addfile(entry)
    work = tmp_path / "work"
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(tmp_path / "a.tar.gz")]
    code = cli.main(["audit", str(work), *args])
    return code, json.loads((work / "scan.json").read_text())["skipped"]


@pytest.mark.skipif(os.name != "posix", reason="needs links")
@pytest.mark.parametrize(
    ("name", "target"), [("tests", "/opt/shared/tests"), ("test_a.py", "../../elsewhere/test_a.py")]
)
def test_a_link_to_outside_makes_an_audit_incomplete(tmp_path, name, target):
    code, skipped = linked_audit(tmp_path, {"app.py": b"x = 1\n"}, {name: target})
    assert code == detector.INCOMPLETE
    assert skipped == [f"Skipped {name}: it is a link to outside the project."]


@pytest.mark.skipif(os.name != "posix", reason="needs links")
def test_links_in_folders_that_are_never_read_do_not_count(tmp_path):
    files = {"app.py": b"x = 1\n", "env/pyvenv.cfg": b""}
    links = {"node_modules/a": "/opt/a", "env/bin/python": "/usr/bin/python3"}
    assert linked_audit(tmp_path, files, links) == (0, [])


@pytest.mark.skipif(os.name != "posix", reason="needs links")
def test_a_link_to_a_file_that_is_read_anyway_loses_nothing(tmp_path):
    code, skipped = linked_audit(tmp_path, {"app.py": b"x = 1\n"}, {"again.py": "app.py"})
    assert (code, skipped) == (0, [])


@pytest.mark.skipif(os.name != "posix", reason="needs links")
@pytest.mark.parametrize(
    ("files", "name", "target", "named"),
    [
        ({"node_modules/t/test_a.py": b""}, "tests", "node_modules/t", "tests/"),
        ({"node_modules/t/test_a.py": b""}, "test_a.py", "node_modules/t/test_a.py", "test_a.py"),
        # Read, but as app code and not as a test.
        ({"data/pull.json": b"{}"}, "tests/pull.json", "../data/pull.json", "tests/pull.json"),
    ],
)
def test_a_link_to_what_is_not_read_in_that_place_is_named(tmp_path, files, name, target, named):
    code, skipped = linked_audit(tmp_path, {"app.py": b"x = 1\n", **files}, {name: target})
    assert code == detector.INCOMPLETE
    assert skipped[0].startswith(f"Skipped {named}: ")


def test_a_slow_scan_of_an_audit_is_named(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(detector, "SCAN_SECONDS", -1)
    _, code = audit(tmp_path, {"app.py": b"x = 1\n"})
    assert code == 1
    assert "the scan took more than -1 seconds" in capsys.readouterr().err
