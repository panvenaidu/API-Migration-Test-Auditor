"""Check what happens when a test takes too long, prints too much or is interrupted.

A small script stands in for Docker. It runs as a real process, like the real client.
"""

import csv
import io
import os
import signal
import subprocess
import threading
import time

import pytest

from auditor.replay import container
from auditor.replay.runner import outcome

GONE = "Error response from daemon: No such container: auditor-x"
GOING = "Error response from daemon: removal of container auditor-x is already in progress"


@pytest.fixture
def docker(monkeypatch, tmp_path):
    """Install a `docker` whose run and rm do what a test needs. Returns the list of its calls."""

    def install(run, rm="exit 0"):
        script = tmp_path / "docker"
        calls = tmp_path / "calls"
        script.write_text(
            f'#!/bin/sh\necho "$1 $2" >> {calls}\ncase $1 in\nrun) {run};;\nrm) {rm};;\nesac\n'
        )
        script.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
        return lambda: [line.split()[0] for line in calls.read_text().splitlines()]

    return install


@pytest.mark.parametrize("status", [0, 1, 7])
def test_a_finished_container_gives_its_output_and_status(docker, status):
    calls = docker(f"echo out; echo err >&2; exit {status}")
    result = container.run("image", ["python"])
    assert (result.exit_status, result.output) == (status, "out\nerr\n")
    assert calls() == ["run"]


def test_a_container_that_cannot_start_is_an_error(docker):
    docker("echo no such image; exit 125")
    with pytest.raises(RuntimeError, match="could not start the container: no such image"):
        container.run("image", ["python"])


@pytest.mark.parametrize(
    "rm",
    ["exit 0", f"echo '{GONE}' >&2; exit 1", f"echo '{GOING}' >&2; exit 1"],
    ids=["removed", "already gone", "being removed"],
)
@pytest.mark.parametrize(
    "run", ["exec sleep 60", "exec sleep 60 >&- 2>&-"], ids=["silent", "closed"]
)
def test_timeout_is_reported_even_if_the_container_just_finished(docker, run, rm):
    calls = docker(f"echo partial log; {run}", rm)
    # The limit also covers the start of the script, which can take over half a second.
    result = container.run("image", ["python"], timeout=3)
    assert (result.exit_status, result.output) == (None, "partial log\n")
    assert outcome(result) == "timeout"
    assert result.seconds < 10
    assert calls() == ["run", "rm"]


@pytest.fixture
def pipes(monkeypatch):
    """Every process that was started, to check that its output was closed."""
    started, popen = [], subprocess.Popen

    def start(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", start)
    return started


STUCK = [
    ("echo Cannot connect to the Docker daemon >&2; exit 1", "Cannot connect"),
    ("exec sleep 60", "no answer in 0.5 seconds"),
]
"""A `docker rm` that fails, and one that never ends."""


@pytest.mark.parametrize(("rm", "said"), STUCK, ids=["fails", "hangs"])
def test_a_container_that_cannot_be_stopped_is_an_error(docker, monkeypatch, pipes, rm, said):
    monkeypatch.setattr(container, "CLEANUP_LIMIT", 0.5)
    docker("exec sleep 60", rm)
    began = time.monotonic()
    message = rf"^Could not stop container auditor-\w+\. .*docker rm --force auditor-\w+.*{said}"
    with pytest.raises(RuntimeError, match=message):
        container.run("image", ["python"], timeout=0.5)
    assert time.monotonic() - began < 10
    assert pipes[0].stdout.closed


@pytest.mark.parametrize(("rm", "said"), STUCK, ids=["fails", "hangs"])
def test_ctrl_c_still_ends_the_command_when_docker_is_stuck(docker, monkeypatch, pipes, rm, said):
    monkeypatch.setattr(container, "CLEANUP_LIMIT", 0.5)
    docker("exec sleep 60", rm)
    began = time.monotonic()
    threading.Timer(1, os.kill, [os.getpid(), signal.SIGINT]).start()
    with pytest.raises(KeyboardInterrupt, match=rf"Could not stop container auditor-.*{said}"):
        container.run("image", ["python"], timeout=30)
    assert time.monotonic() - began < 10
    assert pipes[0].stdout.closed


def test_endless_output_is_stopped_and_never_counts_as_a_result(docker, monkeypatch):
    monkeypatch.setattr(container, "MAX_OUTPUT", 100_000)
    calls = docker("echo 1 passed in 0.01s; exec yes 1 passed in 0.01s")
    result = container.run("image", ["python"], timeout=60)
    assert result.exit_status == container.STOPPED
    assert outcome(result) == "error"
    assert result.output.endswith("auditor: stopped, because it printed more than 0 MB\n")
    assert 100_000 <= len(result.output) < 100_100
    assert result.seconds < 30
    assert calls() == ["run", "rm"]


def test_ctrl_c_removes_the_container(docker):
    calls = docker("exec sleep 60")

    # Late enough for the container to have started.
    threading.Timer(1, os.kill, [os.getpid(), signal.SIGINT]).start()
    with pytest.raises(KeyboardInterrupt):
        container.run("image", ["python"], timeout=30)
    assert calls() == ["run", "rm"]


@pytest.mark.parametrize(
    "name",
    [
        "x,src=/etc",
        "x,bind-recursive=writable,src=/etc",
        'q"uo,te',
        "line\nbreak",
        "return\rcarried",
        "plain",
    ],
)
def test_a_folder_name_cannot_add_a_mount_option(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir(parents=True)
    option = container.mount("/app", folder).removeprefix("--mount=")
    [row] = csv.reader(io.StringIO(option, newline=""), strict=True)
    assert row == ["type=bind", f"src={folder.resolve()}", "dst=/app", "readonly"]


@pytest.mark.parametrize("rm", ["exit 0", "echo daemon is unwell >&2; exit 1"])
def test_a_request_to_end_stops_the_command_also_when_docker_cannot(docker, rm):
    """SIGTERM must not become a failed test, after which the next ones would start."""

    def end(*_):
        raise SystemExit(143)

    calls = docker("exec sleep 60", rm)
    before = signal.signal(signal.SIGTERM, end)
    try:
        threading.Timer(1, os.kill, [os.getpid(), signal.SIGTERM]).start()
        with pytest.raises(SystemExit) as stopped:
            container.run("image", ["python"], timeout=30)
    finally:
        signal.signal(signal.SIGTERM, before)
    assert stopped.value.code == 143
    assert calls() == ["run", "rm"]
