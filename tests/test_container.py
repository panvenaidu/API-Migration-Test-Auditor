"""Check the real isolation. Needs Docker on Linux, so it runs in the replay workflow only."""

import os
import subprocess
from pathlib import Path

import pytest

from auditor.replay import container
from auditor.replay.case import Case

pytestmark = pytest.mark.skipif(
    os.environ.get("AUDITOR_CONTAINER_TESTS") != "1", reason="set AUDITOR_CONTAINER_TESTS=1"
)
FOLDER = Path(__file__).parents[1] / "cases" / "plotroom-483"
IMAGE = Case.model_validate_json((FOLDER / "linux.json").read_bytes()).image


@pytest.fixture(scope="module", autouse=True)
def image():
    container.pull(IMAGE)


def test_isolation_holds(tmp_path):
    container.check_isolation(IMAGE, {"/work": tmp_path})
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("option", "problem"),
    [
        ("--network=none", "network is reachable"),
        ("--read-only", "/var/tmp is writable"),
        ("--cap-drop=ALL", "CapBnd is not empty"),
        ("--security-opt=no-new-privileges", "processes can gain privileges"),
        ("--user=65534:65534", "running as root"),
        ("--pids-limit=128", "pids.max is"),
        ("--memory", "memory.max is"),
        ("--memory-swap", "memory.swap.max is"),
        ("--cpus", "cpu.max is"),
        ("--tmpfs", "/scratch is not usable"),
    ],
)
def test_losing_any_protection_stops_the_replay(monkeypatch, tmp_path, option, problem):
    weaker = [item for item in container.ISOLATION if not item.startswith(option)]
    assert weaker != container.ISOLATION
    monkeypatch.setattr(container, "ISOLATION", weaker)
    with pytest.raises(RuntimeError, match=problem):
        container.check_isolation(IMAGE, {"/work": tmp_path})


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("noexec", "exec", "missing ST_NOEXEC"),
        ("nosuid", "suid", "missing ST_NOSUID"),
        ("nodev", "dev", "missing ST_NODEV"),
        ("size=256m", "size=512m", "/scratch is too large"),
    ],
)
def test_weaker_scratch_space_stops_the_replay(monkeypatch, tmp_path, old, new, problem):
    weaker = [item.replace(old, new) for item in container.ISOLATION]
    assert weaker != container.ISOLATION
    monkeypatch.setattr(container, "ISOLATION", weaker)
    with pytest.raises(RuntimeError, match=problem):
        container.check_isolation(IMAGE, {"/work": tmp_path})


def test_probe_leaves_nothing_in_a_writable_folder(monkeypatch, tmp_path):
    exposed = tmp_path / "exposed"
    exposed.mkdir()
    exposed.chmod(0o777)
    extra = f"--mount=type=bind,src={exposed},dst=/var/tmp"
    monkeypatch.setattr(container, "ISOLATION", [*container.ISOLATION, extra])
    with pytest.raises(RuntimeError, match="/var/tmp is writable"):
        container.check_isolation(IMAGE, {"/work": tmp_path})
    assert list(exposed.iterdir()) == []


def test_time_limit_stops_and_removes_the_container():
    result = container.run(IMAGE, ["python", "-c", "import time; time.sleep(60)"], timeout=3)
    assert result.exit_status is None
    assert result.seconds < 30
    assert_nothing_is_left()


def test_endless_output_stops_and_removes_the_container(monkeypatch):
    monkeypatch.setattr(container, "MAX_OUTPUT", 1024**2)
    result = container.run(IMAGE, ["python", "-c", "while True: print('x' * 1000)"], timeout=60)
    assert result.exit_status == container.STOPPED
    assert result.seconds < 30
    assert_nothing_is_left()


def assert_nothing_is_left():
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter=name=auditor-"],
        capture_output=True,
        check=True,
    )
    assert listed.stdout == b""


def test_scratch_space_does_not_survive():
    write = "open('/scratch/left', 'w').write('x')"
    assert container.run(IMAGE, ["python", "-c", write]).exit_status == 0
    look = "import os, sys; sys.exit(os.path.exists('/scratch/left'))"
    assert container.run(IMAGE, ["python", "-c", look]).exit_status == 0


def test_a_folder_name_cannot_choose_what_is_mounted(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private/host-only.txt").write_text("not for the test")
    folder = tmp_path / f"x,src={tmp_path / 'private'}"
    folder.mkdir(parents=True)
    (folder / "own.txt").write_text("the project's file")
    done = container.run(IMAGE, ["ls", "/app"], {"/app": folder})
    assert (done.exit_status, done.output.split()) == (0, ["own.txt"])
