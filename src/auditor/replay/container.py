"""Run one command in an isolated Linux container.

The container has no network, credentials, capabilities or writable input. It suits reviewed
code only. Unknown code needs a disposable virtual machine.
"""

import csv
import io
import os
import selectors
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import IO

ISOLATION = [
    "--network=none",
    "--read-only",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=65534:65534",
    "--pids-limit=128",
    "--memory=1g",
    "--memory-swap=1g",
    "--cpus=1",
    # Docker also keeps its own copy of the output on disk, without any limit.
    "--log-driver=none",
    "--tmpfs=/scratch:rw,noexec,nosuid,nodev,size=256m,mode=1777",
]
MAX_OUTPUT = 20 * 1024**2
"""Most bytes of output to keep. The longest log of our replays has 28 KB."""
STOPPED = -1
"""Exit status when a container printed more than that. It is never a usable result."""
CLEANUP_LIMIT = 30
"""Seconds that Docker gets to remove a container. Without a limit, a stuck Docker would hold us."""
PROBE = Path(__file__).with_name("probe.py")


@dataclass(frozen=True)
class Execution:
    exit_status: int | None
    """None when the time limit was reached, and STOPPED when it printed too much."""
    output: str
    seconds: float

    @property
    def complete(self) -> bool:
        """Whether the test ended by itself. If not, nothing may be counted in the output."""
        return self.exit_status not in (None, STOPPED)


def pull(image: str) -> None:
    subprocess.run(["docker", "pull", "--quiet", "--platform=linux/amd64", image], check=True)


def mount(target: str, source: Path) -> str:
    """The --mount argument for one read-only folder or file.

    Docker reads it as one row of comma-separated values, and a later src= wins. The path of a
    folder comes from the project, so it is quoted, and a comma in a name stays part of the name.
    """
    row = io.StringIO()
    # The writer quotes a value that holds a character of the line end, so both are named here.
    csv.writer(row, lineterminator="\r\n").writerow(
        ["type=bind", f"src={source.resolve()}", f"dst={target}", "readonly"]
    )
    return f"--mount={row.getvalue().removesuffix(chr(13) + chr(10))}"


def run(
    image: str,
    command: list[str],
    mounts: dict[str, Path] | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 120,
) -> Execution:
    """Run a command with a fresh /scratch. Each mount is read-only.

    If we stop early, we remove the container. Raises if Docker does not confirm that. One gap is
    left: when we stop while Docker is still creating the container, there is nothing to remove
    yet, and an empty container that never started may stay behind.
    """
    name = f"auditor-{uuid.uuid4().hex}"
    args = ["docker", "run", "--rm", f"--name={name}", "--pull=never", "--platform=linux/amd64"]
    args += ISOLATION
    args += [mount(target, source) for target, source in (mounts or {}).items()]
    for key, value in {"HOME": "/scratch", "TMPDIR": "/scratch", **(env or {})}.items():
        args.append(f"--env={key}={value}")
    if "/work" in (mounts or {}):
        args.append("--workdir=/work")
    started = time.monotonic()
    deadline = started + timeout
    output = bytearray()
    status, running = None, True
    client = subprocess.Popen(
        [*args, image, *command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    )
    with client.stdout:
        try:
            if collect(client.stdout, output, deadline):
                status = client.wait(max(0, deadline - time.monotonic()))
                running = False
        except subprocess.TimeoutExpired:
            pass
        except (KeyboardInterrupt, SystemExit) as stopping:
            running = False
            try:
                stop(client, name)
            except RuntimeError as error:
                # Ctrl-C or SIGTERM must still end the whole command, and not only this one test.
                if isinstance(stopping, SystemExit):
                    print(error, file=sys.stderr)
                    raise stopping from error
                raise KeyboardInterrupt(str(error)) from error
            raise
        finally:
            if running:
                stop(client, name)
    text = output[:MAX_OUTPUT].decode(errors="replace")
    if len(output) > MAX_OUTPUT:
        status = STOPPED
        text += f"\nauditor: stopped, because it printed more than {MAX_OUTPUT // 1024**2} MB\n"
    if status == 125:
        raise RuntimeError(f"Docker could not start the container: {text}")
    return Execution(status, text, time.monotonic() - started)


def collect(stream: IO[bytes], output: bytearray, deadline: float) -> bool:
    """Add what the stream says to output. False when time ran out or it said too much."""
    with selectors.DefaultSelector() as ready:
        ready.register(stream, selectors.EVENT_READ)
        while len(output) <= MAX_OUTPUT:
            left = deadline - time.monotonic()
            if left <= 0 or not ready.select(left):
                return False
            data = os.read(stream.fileno(), 64 * 1024)
            if not data:
                return True
            output += data
    return False


def stop(client: subprocess.Popen, name: str) -> None:
    """Stop the client and its container. Stopping only the client would leave the test running.

    The container may already be gone if it finished just as time ran out.
    """
    client.kill()
    client.wait()
    command = ["docker", "rm", "--force", name]
    try:
        done = subprocess.run(command, check=False, capture_output=True, timeout=CLEANUP_LIMIT)
    except subprocess.TimeoutExpired:
        message = f"no answer in {CLEANUP_LIMIT} seconds"
    else:
        message = done.stderr.decode(errors="replace")
        gone = "No such container" in message or "already in progress" in message
        if done.returncode == 0 or gone:
            return
    raise RuntimeError(
        f"Could not stop container {name}. It may still be running. "
        f"Remove it with `{' '.join(command)}`. Docker said: {message}"
    )


def check_isolation(image: str, mounts: dict[str, Path]) -> None:
    """Raise unless a container with these mounts is properly isolated."""
    result = run(
        image,
        ["python", "-I", "-B", "/probe.py", *mounts],
        {**mounts, "/probe.py": PROBE},
        timeout=60,
    )
    if result.exit_status != 0 or "isolation ok" not in result.output:
        # An audit shows only the first line, so the reason must stand there.
        why = (result.output.strip().splitlines() or ["the container said nothing"])[-1]
        raise RuntimeError(
            f"Isolation check failed. Nothing was replayed. The reason: {why}\n{result.output}"
        )
