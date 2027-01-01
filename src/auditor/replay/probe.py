"""Runs inside the container. Exits with an error unless every isolation limit is in force."""

import os
import socket
import sys
import tempfile
from pathlib import Path

# Keep these equal to the limits in container.py. No swap means --memory-swap equals --memory.
LIMITS = {"pids.max": 128, "memory.max": 1024**3, "memory.swap.max": 0}
CPUS = 1
SCRATCH_BYTES = 256 * 1024**2

problems = []

if os.getuid() == 0 or os.getgid() == 0:
    problems.append("running as root")

status = dict(line.split(":\t", 1) for line in Path("/proc/self/status").read_text().splitlines())
for field in ("CapPrm", "CapEff", "CapBnd"):
    if int(status[field], 16):
        problems.append(f"{field} is not empty")
if status["NoNewPrivs"] != "1":
    problems.append("processes can gain privileges")

try:
    socket.create_connection(("1.1.1.1", 443), timeout=3).close()
    problems.append("network is reachable")
except OSError:
    pass
try:
    socket.getaddrinfo("github.com", 443)
    problems.append("DNS works")
except OSError:
    pass

for folder in ["/", "/usr", "/etc", "/var/tmp", *sys.argv[1:]]:
    try:
        if os.path.isdir(folder):
            # Deleted as soon as it is closed, so a failed check leaves nothing behind.
            tempfile.TemporaryFile(dir=folder).close()
        else:
            # Opening for append never truncates, so a failed check cannot damage an input.
            open(folder, "a").close()
        problems.append(f"{folder} is writable")
    except OSError:
        pass
try:
    tempfile.TemporaryFile(dir="/scratch").close()
    scratch = os.statvfs("/scratch")
    for flag in ("ST_NOEXEC", "ST_NOSUID", "ST_NODEV"):
        if not scratch.f_flag & getattr(os, flag):
            problems.append(f"/scratch is missing {flag}")
    if scratch.f_blocks * scratch.f_frsize > SCRATCH_BYTES:
        problems.append("/scratch is too large")
except OSError as error:
    problems.append(f"/scratch is not usable: {error}")

for path in ("/var/run/docker.sock", "/run/docker.sock"):
    if os.path.exists(path):
        problems.append(f"{path} is exposed")
for name in os.environ:
    if any(word in name.upper() for word in ("TOKEN", "SECRET", "PASSWORD", "GITHUB", "ACTIONS")):
        problems.append(f"environment variable {name} is exposed")

for name, limit in LIMITS.items():
    try:
        value = Path("/sys/fs/cgroup", name).read_text().strip()
        # The host may apply a looser limit of its own, so "some limit" is not enough.
        if value == "max" or int(value) > limit:
            problems.append(f"{name} is {value}, not {limit}")
    except (OSError, ValueError) as error:
        problems.append(f"cannot confirm {name}: {error}")
try:
    quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
    if quota == "max" or int(quota) > CPUS * int(period):
        problems.append(f"cpu.max is {quota} {period}, not {CPUS} CPU")
except (OSError, ValueError) as error:
    problems.append(f"cannot confirm cpu.max: {error}")

if problems:
    sys.exit("isolation problems: " + "; ".join(problems))
print("isolation ok")
