"""Build the real packages with `uv build` and look at the files inside.

test_shipped.py reads only the settings. This file checks what comes out, so a changed setting, a
newer build tool or a stray note cannot put more into a package, or leave something out.
A failure names the file and says what is wrong, and never shows what is in the file (quiet.py).
test_package_check.py tests these tests. The first build may download the build tool, hatchling.
"""

import json
import os
import re
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from functools import partial
from pathlib import Path

import pytest
from quiet import check, quiet

ROOT = Path(__file__).parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
NAME = f"{PROJECT['name'].replace('-', '_')}-{PROJECT['version']}"
LIST = Path(__file__).with_name("package_files.txt").read_text(encoding="utf-8").splitlines()
# Written by hand, not read from the folders: a file that nobody approved must not approve itself.
APPROVED = {line for line in LIST if line and not line.startswith("#")}
# The build tool puts these beside the wheel's own metadata, so that an install keeps them.
LICENCES = {"LICENSE", "THIRD_PARTY_NOTICES.md"}
IN_WHEEL = {
    name: f"{NAME}.dist-info/licenses/{name}"
    if name in LICENCES
    else name.removeprefix("src/")
    if name.startswith("src/")
    else f"auditor/shipped/{name}"
    for name in APPROVED
}
ABOUT = {f"{NAME}.dist-info/{n}" for n in ("METADATA", "WHEEL", "RECORD", "entry_points.txt")}
EXPECTED = {
    # The build tool adds the last four itself. Only PKG-INFO is not in the repository.
    "source": APPROVED | {"README.md", "pyproject.toml", ".gitignore", "PKG-INFO"},
    "wheel": set(IN_WHEEL.values()) | ABOUT,
}
PRIVATE = {
    "a folder on someone's computer": r"/Users/\w|/home/\w|[A-Z]:\\Users|Downloads/|Auditor-Private",
    "a conversation": r"\b(?:cmsg|cse|session)_\w{8,}|claude\.ai/|chatgpt\.com/",
    "a mail address": r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}",
    "a token or key": r"\bgh[pousr]_\w{16,}|\bgithub_pat_\w{20,}|\bsk-[\w-]{16,}|BEGIN [A-Z ]*PRIVATE KEY",
}


class Files(dict):
    """The content of each file, by name. pytest can print the value of a fixture, so hide it."""

    def __repr__(self):
        return f"<{len(self)} files>"


def run(*command, **options):
    # What a command prints can quote a file. Nothing here may pass it on.
    return subprocess.run(
        command, check=False, capture_output=True, encoding="utf-8", timeout=300, **options
    )


@pytest.fixture(scope="module")
@quiet
def built(tmp_path_factory):
    """Both packages. The wheel is built from the source package."""
    out = tmp_path_factory.mktemp("dist")
    done = run(os.environ.get("UV", "uv"), "build", "--out-dir", out, ROOT)
    check(done.returncode == 0, "`uv build` failed. Run it by hand to see why")
    with tarfile.open(out / f"{NAME}.tar.gz") as package:
        source = Files(
            (member.name.removeprefix(f"{NAME}/"), package.extractfile(member).read())
            for member in package
            if member.isfile()
        )
    with zipfile.ZipFile(out / f"{NAME}-py3-none-any.whl") as package:
        wheel = Files((name, package.read(name)) for name in package.namelist())
    return {"source": source, "wheel": wheel}


@pytest.mark.parametrize("package", ["source", "wheel"])
@quiet
def test_a_package_holds_only_the_approved_files(built, package):
    extra = sorted(built[package].keys() - EXPECTED[package])
    missing = sorted(EXPECTED[package] - built[package].keys())
    check(not extra, "\n".join(["not approved in tests/package_files.txt:", *extra]))
    check(not missing, "\n".join(["missing:", *missing]))


@quiet
def test_the_packaged_files_are_the_ones_in_the_repository(built):
    changed = [
        name
        for name in sorted(APPROVED)
        if not (ROOT / name).read_bytes()
        == built["source"].get(name)
        == built["wheel"].get(IN_WHEEL[name])
    ]
    check(not changed, "\n".join(["not the same as in the repository:", *changed]))


@pytest.mark.parametrize("package", ["source", "wheel"])
@quiet
def test_nothing_private_is_in_a_package(built, package):
    found = [
        f"{name}: {kind}"
        for name, content in built[package].items()
        for kind, pattern in PRIVATE.items()
        if re.search(pattern, content.decode(errors="replace"))
    ]
    check(not found, "\n".join(["private text:", *found]))


@quiet
def test_the_wheel_works_without_the_repository(built, tmp_path):
    installed, empty = tmp_path / "installed", tmp_path / "empty"
    empty.mkdir()
    for name, content in built["wheel"].items():
        (installed / name).parent.mkdir(parents=True, exist_ok=True)
        (installed / name).write_bytes(content)

    env = {**os.environ, "PYTHONPATH": str(installed), "PYTHONUTF8": "1"}
    python = partial(run, sys.executable, cwd=empty, env=env)
    ask = (
        "import json, auditor.shipped as s;"
        "print(json.dumps([s.INSTALLED, *map(str, (s.RULES, s.NOTES, s.REQUIREMENTS))]))"
    )
    data = installed.resolve() / "auditor/shipped"
    files = ("rules/github", "evaluation/retrieval/notes.json", "cases/requirements.txt")
    asked = python("-c", ask)
    check(asked.returncode == 0, "the installed tool does not start")
    places = [True, *(str(data / name) for name in files)]
    check(json.loads(asked.stdout) == places, "the installed tool looks for its files elsewhere")

    entry = built["wheel"][f"{NAME}.dist-info/entry_points.txt"].decode().splitlines()
    check("auditor = auditor.cli:main" in entry, "the wheel gives no `auditor` command")
    start = "import sys; from auditor.cli import main; sys.exit(main())"
    version = python("-c", start, "--version")
    check(version.returncode == 0, "`auditor --version` failed")
    check(version.stdout.split()[-1] == PROJECT["version"], "the wheel gives another version")
    checked = python("-c", start, "check", data / "rules/github")
    rules = sorted(name for name in APPROVED if name.startswith("rules/github/"))
    refused = [name for name in rules if f"{data / name}: valid rule " not in checked.stdout]
    check(not refused, "\n".join(["`auditor check` refused:", *refused]))
    check(checked.returncode == 0, "`auditor check` failed")
