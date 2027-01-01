"""Say whether today's detector alerts on a project, and nothing else.

    uv run --python 3.14.6 python evaluation/has_alert.py /path/to/project

The session that labels the third detection test uses it to find cases (docs/detection-test-3.md).
Run it only in a clean copy of the repository, at the commit that froze the rules.
It must not learn which alerts the new check calls less likely, so this never prints that, or a
file or a line. Nothing in the project is run.
"""

import argparse
import hashlib
import platform
import sys
from pathlib import Path

from auditor import records
from auditor.discover import detector

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.14.6"
RULES = {
    "merge_commit_sha": "rules/github/2026-03-10-pull-merge-commit-sha.json",
    "assignee": "rules/github/2026-03-10-assignee.json",
}
FROZEN = {
    "src/auditor/discover/detector.py": "5cef7de13f9d5b29f888e80ed6dab92434572c96b5ebc417bf9121496f15898c",
    RULES["merge_commit_sha"]: "1ed5968d8bd982ae9c42c8c404b9df31cf7f1a590b6a7375193e3601a4d744a7",
    RULES["assignee"]: "6609732e86b0a872c66ba2222aef18d78f36d3efc5e00966c8523a7c84d255e6",
}
"""The sha256 of each file the third test depends on. They stay the same until its result exists."""


def not_frozen() -> list[str]:
    """Every file that is not the frozen one, in this repository or as Python imported it."""
    problems = [
        f"{name} is not the frozen file"
        for name, expected in FROZEN.items()
        if hashlib.sha256((ROOT / name).read_bytes()).hexdigest() != expected
    ]
    for module, path in (
        (detector, "src/auditor/discover/detector.py"),
        (records, "src/auditor/records.py"),
    ):
        if Path(module.__file__).resolve() != ROOT / path:
            name = Path(path).stem
            problems.append(f"the imported {name} is not this repository's")
    return problems


def alerts(folder: Path) -> dict[str, bool]:
    """For each field: whether there is at least one candidate, likely or not."""
    project = detector.read_project(folder)
    found = {}
    for field, path in RULES.items():
        rule = records.load_record((ROOT / path).read_bytes())
        found[field] = any(
            detector.mocks(project, alert.field) for alert in detector.alerts(project, [rule])
        )
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    folder = parser.parse_args(argv).folder
    problems = not_frozen()
    if platform.python_version() != PYTHON:
        problems.append(f"Python is {platform.python_version()}, not {PYTHON}")
    if not folder.is_dir():
        problems.append("the project folder does not exist")
    for problem in problems:
        print(f"refused: {problem}", file=sys.stderr)
    if problems:
        return 2
    for field, alert in alerts(folder).items():
        print(f"{field}: {'yes' if alert else 'no'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
