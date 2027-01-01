"""Time limits: slow work stops in a clean place, leaves nothing half-done and gives no answer."""

import gzip
import io
import itertools
import os
import signal
import subprocess
import sys
import tarfile
import textwrap

import pytest

from auditor import archives, cli
from auditor.discover import detector

REPOSITORY, COMMIT = "https://github.com/fixture/shipper", "1" * 40


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves one second each time it is asked."""
    ticks = itertools.count()
    monkeypatch.setattr(archives.time, "monotonic", lambda: float(next(ticks)))


def archive(path, files):
    with tarfile.open(path, "w:gz") as tar:
        for number in range(files):
            entry = tarfile.TarInfo(f"p/{number}.py")
            entry.size = 6
            tar.addfile(entry, io.BytesIO(b"x = 1\n"))
    return path


def test_unpacking_stops_at_its_deadline_and_leaves_nothing(tmp_path, clock):
    saved = archive(tmp_path / "a.tar.gz", 200)
    with pytest.raises(archives.TooSlow, match="took more than 50 seconds"):
        archives.unpack(saved, tmp_path / "new", seconds=50)
    assert not (tmp_path / "new").exists()


def test_empty_gzip_parts_cannot_pass_the_deadline(tmp_path, clock):
    """gzip reads them one after another inside a single call, and gives nothing back."""
    saved = tmp_path / "a.tar.gz"
    saved.write_bytes(gzip.compress(b"") * 100_000)
    with pytest.raises(archives.TooSlow):
        archives.unpack(saved, tmp_path / "new", seconds=5)
    assert not (tmp_path / "new").exists()


def test_an_ordinary_archive_is_within_the_deadline(tmp_path):
    assert archives.unpack(archive(tmp_path / "a.tar.gz", 20), tmp_path / "new") == []
    assert len(list((tmp_path / "new/p").iterdir())) == 20


class Trickle(io.BytesIO):
    """A server that sends one byte at a time and never ends."""

    url = "https://example.com/a"

    def read(self, size=-1):
        return b"x"


def test_a_download_that_trickles_is_stopped(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(archives.urllib.request, "urlopen", lambda url, timeout: Trickle())
    with pytest.raises(archives.TooSlow, match="the download was stopped"):
        archives.download("https://example.com/a", tmp_path / "a", seconds=5)
    assert list(tmp_path.iterdir()) == []


def run_audit(tmp_path):
    saved = archive(tmp_path / "a.tar.gz", 5)
    args = ["--repository", REPOSITORY, "--commit", COMMIT, "--archive", str(saved)]
    return cli.main(["audit", str(tmp_path / "work"), *args])


@pytest.mark.parametrize(
    ("where", "name"), [(archives, "UNPACK_SECONDS"), (detector, "SCAN_SECONDS")]
)
def test_a_too_slow_audit_writes_no_report(tmp_path, capsys, monkeypatch, where, name):
    if where is archives:
        unpack = archives.unpack
        monkeypatch.setattr("auditor.replay.case.unpack", lambda a, f: unpack(a, f, seconds=-1))
    else:
        monkeypatch.setattr(detector, name, -1)
    assert run_audit(tmp_path) == 1
    assert "took more than -1 seconds" in capsys.readouterr().err
    assert not (tmp_path / "work").exists()


def test_a_too_slow_scan_gives_no_candidates(tmp_path, capsys, monkeypatch):
    (tmp_path / "project").mkdir()
    (tmp_path / "project/app.py").write_text("x = 1\n")
    monkeypatch.setattr(detector, "SCAN_SECONDS", -1)
    args = ["discover", str(tmp_path / "project"), "--repository", REPOSITORY]
    args += ["--commit", COMMIT, "--out", str(tmp_path / "out")]
    assert cli.main(args) == 1
    assert "the scan took more than -1 seconds, so there is no answer" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.skipif(os.name != "posix", reason="needs POSIX signals")
def test_a_request_to_end_removes_what_was_half_made(tmp_path):
    saved = archive(tmp_path / "a.tar.gz", 5)
    script = textwrap.dedent(f"""
        import os, signal, sys
        from auditor import cli
        from auditor.audit import workspace

        def stop_in_the_middle(*_):
            os.kill(os.getpid(), signal.SIGTERM)

        workspace.write_draft = workspace.detect = stop_in_the_middle
        sys.exit(cli.main(["audit", {str(tmp_path / "work")!r}, "--repository", {REPOSITORY!r},
                           "--commit", {COMMIT!r}, "--archive", {str(saved)!r}]))
    """)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    done = subprocess.run(
        [sys.executable, "-c", script], env={**os.environ, "TMPDIR": str(scratch)}, check=False
    )
    assert done.returncode == 128 + signal.SIGTERM
    assert not (tmp_path / "work").exists()
    assert list(scratch.iterdir()) == []


def test_the_handler_is_put_back(tmp_path):
    before = signal.getsignal(signal.SIGTERM)
    cli.main(["check", str(tmp_path)])
    assert signal.getsignal(signal.SIGTERM) is before
