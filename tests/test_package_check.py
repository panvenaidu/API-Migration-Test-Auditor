"""Test the package tests: run test_package.py on a small copy of the repository, with mistakes."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from quiet import check, quiet

ROOT = Path(__file__).parents[1]
NEEDED = (
    *(
        "pyproject.toml",
        "README.md",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        ".gitignore",
        "src/auditor",
        "rules/github",
    ),
    *("evaluation/retrieval/notes.json", "cases/requirements.txt"),
    *("tests/test_package.py", "tests/package_files.txt", "tests/quiet.py"),
)
RULES = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "rules/github").glob("*"))
# All made up. None of these is, or was, a real name, address or key.
MADE_UP = {
    "a folder on someone's computer": "/Users/quillfeather/Secret-Folder",
    "a conversation": "cmsg_000000MADEUP",
    "a mail address": "quillfeather@example.org",
    "a token or key": "ghp_0000MADEUP0000MADEUP",
}


@pytest.fixture
def copy(tmp_path):
    """What the build and its tests need, in a folder whose name has spaces and other letters."""
    folder = tmp_path / "a copy für 日本"
    for name in NEEDED:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / name).is_dir():
            ignore = shutil.ignore_patterns("__pycache__")
            shutil.copytree(ROOT / name, folder / name, ignore=ignore)
        else:
            shutil.copy(ROOT / name, folder / name)
    return folder


def package_tests(copy, *options):
    """Run the package tests of the copy. Their temporary folder has spaces in its name too.

    Gives what they printed, and the names of the tests that failed.
    """
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "tests/test_package.py"]
    env = {name: value for name, value in os.environ.items() if not name.startswith("PYTEST_")}
    printed = subprocess.run(
        [*command, f"--basetemp={copy.parent / 'temporary files für 日本'}", *options],
        check=False,
        cwd=copy,
        env={**env, "PYTHONUTF8": "1"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        timeout=300,
    ).stdout
    check(re.search(r"\d (passed|failed|error).* in ", printed), "the package tests did not run")
    return printed, re.findall(r"^(?:FAILED|ERROR) \S+::(\S+)", printed, re.MULTILINE)


@quiet
def test_folder_names_may_have_spaces_and_other_letters(copy):
    _, failed = package_tests(copy)
    check(not failed, "\n".join(["failed in the copy:", *failed]))


@pytest.mark.parametrize(
    "stray",
    [
        "src/auditor/working_notes.py",
        "src/auditor/audit/working_notes.json",
        "rules/github/working_notes.json",
        "rules/github/working_notes.py",
    ],
)
@quiet
def test_a_file_that_nobody_approved_is_found(copy, stray):
    (copy / stray).write_text("{}\n")
    printed, failed = package_tests(copy, "-k", "holds_only")
    # In both packages, not only in the source package.
    check(len(failed) == 2, f"{len(failed)} of 2 tests failed")
    check(stray in printed, "the file is not named")


@quiet
def test_an_approved_file_that_is_missing_is_found(copy):
    (copy / "src/auditor/archives.py").unlink()
    printed, failed = package_tests(copy, "-k", "holds_only")
    check(len(failed) == 2, f"{len(failed)} of 2 tests failed")
    check("auditor/archives.py" in printed, "the file is not named")


# Each of these puts the private text somewhere else, and gives what the tests must say about it.


def in_a_data_file(copy):
    """A private file takes the place of a real one, so the comparison of contents sees it too."""
    (copy / "private.txt").write_text("\n".join(MADE_UP.values()))
    settings = copy / "pyproject.toml"
    text = settings.read_text(encoding="utf-8")
    text = text.replace('"cases/requirements.txt" = ', '"private.txt" = ')
    text = text.replace("only-include = [", 'only-include = [\n"private.txt",')
    settings.write_text(text, encoding="utf-8")
    names = ("private.txt", "auditor/shipped/cases/requirements.txt")
    return [f"{name}: {kind}" for name in names for kind in MADE_UP]


def in_a_rule(copy):
    """The ID of each rule is private text, which also makes the rule invalid."""
    said = []
    for name, (kind, value) in zip(RULES, MADE_UP.items(), strict=True):
        rule = json.loads((copy / name).read_text(encoding="utf-8"))
        (copy / name).write_text(json.dumps({**rule, "id": value}), encoding="utf-8")
        said += [f"{name}: {kind}", f"auditor/shipped/{name}: {kind}", f"\n{name}\n"]
    return [*said, "`auditor check` refused:"]


def in_an_error_of_the_tool(copy):
    with (copy / "src/auditor/shipped.py").open("a", encoding="utf-8") as code:
        code.write(f"\nraise ValueError({' '.join(MADE_UP.values())!r})\n")
    return [
        "the installed tool does not start",
        *(f"auditor/shipped.py: {kind}" for kind in MADE_UP),
    ]


def in_the_settings(copy):
    """The build tool refuses this, and quotes it."""
    settings = copy / "pyproject.toml"
    text = settings.read_text(encoding="utf-8")
    wrong = json.dumps(list(MADE_UP.values()))[1:]
    text = text.replace("dependencies = [", f"dependencies = [{wrong[:-1]}, ", 1)
    settings.write_text(text, encoding="utf-8")
    return ["`uv build` failed"]


@pytest.mark.parametrize(
    "options",
    [(), ("--tb=short",), ("-vv", "--showlocals"), ("-vv", "--showlocals", "--full-trace", "-rA")],
    ids=" ".join,
)
@pytest.mark.parametrize(
    "put", [in_a_data_file, in_a_rule, in_an_error_of_the_tool, in_the_settings]
)
@quiet
def test_a_failure_never_shows_the_private_text(copy, put, options):
    said = put(copy)
    printed, failed = package_tests(copy, *options)
    shown = [kind for kind, value in MADE_UP.items() if value in printed]
    check(not shown, "\n".join(["shown in the output:", *shown]))
    check(failed, "no test failed")
    unsaid = [line.strip() for line in said if line not in printed]
    check(not unsaid, "\n".join(["not reported:", *unsaid]))


@pytest.mark.parametrize("options", [(), ("-vv", "--showlocals", "--full-trace")], ids=" ".join)
@quiet
def test_an_unexpected_error_gives_only_its_type_and_line(copy, options):
    """The tests themselves break while they hold private text."""
    tests = copy / "tests/test_package.py"
    value = MADE_UP["a mail address"]
    # Written in two halves, because pytest may show the lines of a test.
    half = len(value) // 2
    broken = f"\n\n@quiet\ndef test_broken():\n    int({value[:half]!r} + {value[half:]!r})\n"
    tests.write_text(tests.read_text(encoding="utf-8") + broken, encoding="utf-8")
    printed, failed = package_tests(copy, "-k", "broken", *options)
    check(failed == ["test_broken"], "the broken test did not fail")
    check(value not in printed, "shown in the output")
    check("ValueError at line " in printed, "the type and the line are not given")
