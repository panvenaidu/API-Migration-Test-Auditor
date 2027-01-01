"""Sort cases so that a person reads the likely bugs first. Never drops a case.

A case is one project and one rule. Each signal found in the app gives one point, and more
points means read it sooner. A missing signal only moves a case down. The rules for changing
and testing this file are in docs/detection-test-2.md.

The project is read without running it, with the same reader as the detector.
"""

import ast
import os
import re
import tomllib
import warnings
from collections.abc import Iterable
from pathlib import Path

from auditor.discover.detector import (
    MAX_BYTES,
    SKIP_FOLDERS,
    Project,
    field_name,
    field_reads,
    route_segment,
    versions,
)
from auditor.records import Rule

VERSION_IN_TEXT = "version-in-text"
LIBRARY_VERSION = "library-version"
READ_NEAR_ROUTE = "read-near-route"
CHANGES = (VERSION_IN_TEXT, LIBRARY_VERSION, READ_NEAR_ROUTE)
"""The changes that were kept, in the order they were tried. Without them, the sorter uses the
detector's three signals: the version, the field read and the route. Decision 22 says why the
fourth planned change was dropped."""

HEADER = re.compile(
    r"(?:^[ \t]*|['\"]|(?:-H|--header)[ \t=]*)"
    r"x-github-api-version['\"]?\s*[:=]\s*['\"]?(\d{4}-\d{2}-\d{2})",
    re.IGNORECASE | re.MULTILINE,
)
"""The version header with its value, inside longer text. It must stand where a header stands: at
the start of a line, after a quote, or after -H. In the middle of a sentence it does not count.
Limit: a message that quotes the whole header still counts, even if it says not to use it."""

Version = tuple[int, ...]
ANY_VERSION: Version = (0, 0, 0, 0)
LIBRARY, LIBRARY_SINCE, LIBRARY_DEFAULT = "githubkit", (0, 15, 0, 0), "2026-03-10"
"""githubkit asks for 2026-03-10 by default from 0.15.0. Read from its packages, 23 December 2026."""
IMPORTS_LIBRARY = re.compile(rf"^\s*(?:from|import)\s+{LIBRARY}\b", re.MULTILINE)
LOCK_FILES = frozenset({"uv.lock", "poetry.lock"})
REQUIREMENT_FILES = re.compile(r"pyproject\.toml|setup\.(?:py|cfg)|requirements.*\.txt")
MAX_LOCK_BYTES = 20 * MAX_BYTES
REQUIREMENT = re.compile(
    rf"(?<![\w.-]){LIBRARY}(?![\w.-])(?:\[[^\]]*\])?['\"]?"
    r"(?P<poetry>\s*=\s*(?:\{[^}\n]*?version\s*=\s*)?['\"])?"
    r"\s*\(?(?P<range>[\s\w.*,<>=!~^|+-]*)"
)
LIMIT = re.compile(r"(===|==|!=|~=|>=|<=|<|>|\^|~)\s*(\d[\w.*+-]*)")
PRE_RELEASE = re.compile(r"[._-]?(?:a|b|c|rc|alpha|beta|pre|preview|dev)[._-]?\d*", re.IGNORECASE)


def signals(
    folder: Path, project: Project, rule: Rule, changes: Iterable[str] = CHANGES
) -> dict[str, bool]:
    """What the app shows for this rule. Every True is one point."""
    changes = frozenset(changes)
    if unknown := changes - set(CHANGES):
        raise ValueError(f"unknown changes: {sorted(unknown)}")
    names = {field_name(match.field_path) for match in rule.matches}
    segments = {route_segment(match.route) for match in rule.matches}
    read_in = {hit.path for name in names for hit in field_reads(project, name)}
    route_in = route_files(project, segments)

    named = {hit.value for hit in versions(project)}
    if VERSION_IN_TEXT in changes:
        named |= versions_in_text(project)
    if LIBRARY_VERSION in changes and not named and library_sets_version(folder, project):
        named = {LIBRARY_DEFAULT}  # a version the app names itself wins over the library's

    found = {
        "version": any(version >= rule.api_version for version in named),
        "read": bool(read_in),
        "route": bool(route_in),
    }
    if READ_NEAR_ROUTE in changes:
        found["read_near_route"] = bool(read_in & route_in)
    return found


def points(folder: Path, project: Project, rule: Rule, changes: Iterable[str] = CHANGES) -> int:
    return sum(signals(folder, project, rule, changes).values())


def route_files(project: Project, segments: set[str]) -> set[str]:
    """App files with a string that names one of the route parts, split on / and ?.

    The same test as the detector's routes(), in one pass, because a rule can have 20 parts.
    """
    return {
        file.path
        for file in project.app()
        if any(
            not segments.isdisjoint(re.split(r"[/?]", text))
            for text in [*(value for value, _ in file.strings), *file.json_values]
        )
    }


# The version inside longer text.


def versions_in_text(project: Project) -> set[str]:
    """Versions written next to the header's name inside one string, in app code or settings."""
    found = set()
    for file in project.app():
        named = [(text, line) for text, line in file.strings if HEADER.search(text)]
        if named:
            notes = docstrings(file.text)
            named = [text for text, line in named if (text, line) not in notes]
        for text in [*named, *file.json_values]:
            found.update(HEADER.findall(text))
    return found


def docstrings(code: str) -> set[tuple[str, int]]:
    """Strings that stand alone as a statement. They explain the code and do nothing."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        tree = ast.parse(code)
    return {
        (node.value.value, node.value.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    }


# The version set by a library.


def library_sets_version(folder: Path, project: Project) -> bool:
    """The app imports the library, and every version the project may install has the new default.

    A lock file decides if there is one. Otherwise each requirement must rule out every older
    version: `githubkit>=0.14` allows both, so it does not count. When the files disagree, one
    cannot be read, or a requirement rules out the locked version, the answer is no. Limit: the name alone in another list of the same files,
    such as a linter's, counts as a requirement that allows every version.
    """
    if not any(IMPORTS_LIBRARY.search(f.text) for f in project.app() if f.path.endswith(".py")):
        return False
    locked: list[Version] = []
    required: list[str] = []
    for path in dependency_files(folder):
        try:
            if path.stat().st_size > MAX_LOCK_BYTES:
                return False
            text = path.read_text(encoding="utf-8")
            if path.name in LOCK_FILES:
                locked += [
                    number(package["version"])
                    for package in tomllib.loads(text).get("package", [])
                    if package["name"] == LIBRARY
                ]
            else:
                required += requirements(text)
        except (OSError, ValueError, LookupError, TypeError, AttributeError):
            return False  # unreadable, not UTF-8 or not a valid lock file
    if not all(any(allows(wanted, version) for version in locked) for wanted in required if locked):
        return False  # a requirement rules out what is locked
    oldest = locked or [lowest(wanted) for wanted in required]
    return bool(oldest) and min(oldest) >= LIBRARY_SINCE


def dependency_files(folder: Path) -> list[Path]:
    """Lock and requirement files, skipping the same folders as the detector."""
    found = []
    for parent, subfolders, names in os.walk(folder):
        subfolders[:] = sorted(name for name in subfolders if name not in SKIP_FOLDERS)
        for name in sorted(names):
            path = Path(parent, name)
            wanted = name in LOCK_FILES or REQUIREMENT_FILES.fullmatch(name)
            if wanted and not path.is_symlink():
                found.append(path)
    return found


def requirements(text: str) -> list[str]:
    """The version range of each requirement on the library. Empty means any version.

    Comments do not count.
    """
    found = []
    for line in text.splitlines():
        for match in REQUIREMENT.finditer(line.split("#")[0]):
            wanted = match["range"].split(" --")[0].strip()  # pip options, such as --hash
            if match["poetry"]:  # poetry's bare "0.15.1" means exactly that version
                wanted = re.sub(r"(^|\|)\s*(?=\d)", r"\1==", wanted)
            found.append(wanted if re.search(r"[<>~^!]|==", wanted) else "")
    return found


def lowest(wanted: str) -> Version:
    """The oldest version a range allows. Poetry can give a choice: "^0.14 || ^0.15"."""
    return min(
        max(
            (number(version) for sign, version in LIMIT.findall(choice) if sign[0] not in "<!"),
            default=ANY_VERSION,
        )
        for choice in re.split(r"\|+", wanted)
    )


def allows(wanted: str, version: Version) -> bool:
    """The range includes this version. A range that is not understood does not."""
    return any(
        not LIMIT.sub("", choice).strip(" \t,")
        and all(within(version, sign, limit) for sign, limit in LIMIT.findall(choice))
        for choice in re.split(r"\|+", wanted)
    )


def within(version: Version, sign: str, limit: str) -> bool:
    bound = number(limit)
    given = min(len(re.findall(r"\d+", limit.split("*")[0])), 3) if "*" in limit else 4
    match sign:
        case "==" | "===":
            return version[:given] == bound[:given]
        case "!=":
            return version[:given] != bound[:given]
        case ">=":
            return version >= bound
        case "<=":
            return version <= bound
        case ">":
            return version > bound
        case "<":
            return version < bound
    parts = len(re.match(r"\d+(?:\.\d+)*", limit)[0].split("."))
    if sign == "~=":  # ~=0.15.1 stays in 0.15, and ~=0.15 stays in 0
        same = min(parts - 1, 3)
    elif sign == "~":  # ~0.15.1 and ~0.15 stay in 0.15
        same = min(parts, 2)
    else:  # ^0.15.1 stays in 0.15, and ^1.2 stays in 1: up to the first part that is not 0
        same = next((i for i, part in enumerate(bound[:parts], 1) if part), parts)
    return version >= bound and version[:same] == bound[:same]


def number(version: str) -> Version:
    """Three numbers, then -1 for a pre-release: 0.15 is 0.15.0, and 0.15.0rc1 comes before it."""
    release = re.match(r"\d+(?:\.\d+)*", version)
    if not release:
        raise ValueError(f"not a version: {version}")
    parts = [int(part) for part in release[0].split(".")[:3]]
    early = PRE_RELEASE.match(version, release.end())
    return (*parts, *[0] * (3 - len(parts)), -1 if early else 0)
