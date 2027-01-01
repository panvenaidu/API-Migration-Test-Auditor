"""The one-time final test: does the sorter save reading? The rules are in docs/detection-test-2.md.

    uv run --python 3.14.6 python -I evaluation/score_sorting.py \\
        --labels /path/outside/the/repo/test.json --cache /some/empty/folder [--check]

--check says if everything is ready, and stops before it downloads or runs anything.

The labels file is private and stays outside this repository, because some of its projects may
have live bugs. It is a list of cases in the same form as the practice file:

    {"repository": "o/r", "commit": "...", "archive_url": "...",
     "archive_sha256": "...", "field": "assignee", "label": "confirmed", "checked_by_owner": true}

The run is refused before the labels file is opened when:
- LABELS_SHA256 is not set;
- the sorter, the detector it reads with, the measure or a rule is not the frozen file;
- the Python version is another one;
- a private file or folder is inside the repository, or the cache is not empty;
- a result exists, or an attempt was already written down.

Then the file's sha256 is checked, and only then is it parsed. The number of cases, the labels
and the owner's checks must fit the rules.

It runs once:
- Every project is downloaded, its sha256 checked and its files unpacked first. If this fails, no
  method has run, so a new try with an empty cache is allowed.
- Just before the first method reads a project, the attempt is written down in ATTEMPTS, under
  the sha256 of the labels. Only one run can create that file.
- From then on every other run is refused, also when this one fails, is stopped or loses power.
  Only the owner can decide what happens next. Do not delete the file to try again.

Nothing in a project is run. The results are written at the end, for all cases together.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from functools import cache
from http.client import HTTPException
from pathlib import Path
from types import ModuleType

from auditor.discover import detector, sorter
from auditor.records import Rule
from auditor.replay.case import Source

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "evaluation" / "results" / "detection-2.md"

ATTEMPTS = Path.home() / ".api-migration-test-auditor"
"""Where the one attempt is written down. Outside the repository, and the same for every copy of
the repository, of the labels and of the cache on this computer. It names no project. Another
computer has its own, so use one computer."""

LABELS_SHA256: str | None = "4cef00282daa69cd2db06dd328a3682d5cd150627163c45621b915af4ee8f62e"
"""The final test labels, 30 cases. Final on 25 December 2026, before any method ran on them."""
CASES = {"merge_commit_sha": 15, "assignee": 15}
RULES = {
    "merge_commit_sha": "rules/github/2026-03-10-pull-merge-commit-sha.json",
    "assignee": "rules/github/2026-03-10-assignee.json",
}
PYTHON = "3.14.6"
SORTER_COMMIT = "bed70de06efa4c6751c0fcdf7a39a97b8b12cfdd"
FROZEN = {
    "src/auditor/discover/sorter.py": "6e0ab8dbd2865e8a07660429a0ee9dd4bf0a66a632ab2de359eac2f10ad4d4f1",
    "src/auditor/discover/detector.py": "0c2007adfc4981106f780f2ad555d765c68f0f1df52cf56782bcfb5edb55153a",
    "evaluation/sorting.py": "009ab2e49ccb0206872415778f35d24a7ee583073dbbf887faf29b3d8dd69111",
    "rules/github/2026-03-10-pull-merge-commit-sha.json": "1ed5968d8bd982ae9c42c8c404b9df31cf7f1a590b6a7375193e3601a4d744a7",
    "rules/github/2026-03-10-assignee.json": "6609732e86b0a872c66ba2222aef18d78f36d3efc5e00966c8523a7c84d255e6",
}
"""The sha256 of each file the numbers depend on, at SORTER_COMMIT."""
OLD_COMMIT = "2969d0e0b9f75fb931d4c51ee0f7700af53df74e"
OLD_SHA256 = "2c5ef55df240bd72149deb6a8def243d5c8e0509348d36223493b05bff8ac136"
"""The old detector, frozen before scoring."""

PLAIN, OLD, NEW = "Plain search", "Old detector", "New sorter"
TOP_SCORE = 4
"""Every signal found. Used only for the extra precision and recall counts."""
MINIMUM_CONFIRMED = 5


def load(name: str, path: Path) -> ModuleType:
    """Import one file by its path. python -I does not look in this folder."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sorting = load("sorting", ROOT / "evaluation" / "sorting.py")


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, check=False, capture_output=True)


def not_frozen() -> list[str]:
    """Every file that is not the frozen one, in this repository or as Python imported it."""
    problems = [
        f"{name} is not the frozen file"
        for name, expected in FROZEN.items()
        if sha256((ROOT / name).read_bytes()) != expected
    ]
    for module in (sorter, detector):
        name = module.__name__.rsplit(".", 1)[-1]
        if Path(module.__file__).resolve() != ROOT / "src/auditor/discover" / f"{name}.py":
            problems.append(f"the imported {name} is not this repository's")
    return problems


def attempt_file() -> Path:
    return ATTEMPTS / f"final-test-{LABELS_SHA256}.json"


def preflight(labels: Path, private_out: Path, cache: Path) -> list[str]:
    """Every reason not to run, found without opening the labels. Empty means go on."""
    problems = not_frozen()
    if LABELS_SHA256 is None:
        problems.append("LABELS_SHA256 is not set: the test labels are not final yet")
    elif os.path.lexists(attempt_file()):
        problems.append(f"the final test runs only once, and an attempt is in {attempt_file()}")
    if platform.python_version() != PYTHON:
        problems.append(f"Python is {platform.python_version()}, not {PYTHON}")
    if any(path.resolve().is_relative_to(ROOT) for path in (labels, private_out, cache)):
        problems.append("the labels, the private output and the cache must be outside this folder")
    if not labels.is_file():
        problems.append("the labels file does not exist")
    if cache.exists() and (not cache.is_dir() or any(cache.iterdir())):
        problems.append("the cache must be an empty folder")
    if PUBLIC.exists() or private_out.exists():
        problems.append("a result exists: the final test runs only once")
    if git("status", "--porcelain").stdout.strip():
        problems.append("this copy of the repository has changes that are not committed")
    return problems


def reserve(details: dict[str, str]) -> bool:
    """Write the attempt down before scoring. False when another run was first.

    Creating the file is one step for the system, so two runs can never both succeed. It is
    pushed to the disk before any method runs.
    """
    ATTEMPTS.mkdir(parents=True, exist_ok=True)
    try:
        with attempt_file().open("x", encoding="utf-8") as file:
            json.dump(details | {"status": "scoring started"}, file, indent=2)
            file.flush()
            os.fsync(file.fileno())
    except FileExistsError:
        return False
    folder = os.open(ATTEMPTS, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return True


def record(details: dict[str, str], status: str) -> None:
    """Replace the status in one step, so the file is never missing or half written."""
    new = attempt_file().with_suffix(".new")
    new.write_text(json.dumps(details | {"status": status}, indent=2), encoding="utf-8")
    new.replace(attempt_file())


def checked(case: dict) -> bool:
    return case.get("checked_by_owner") is True


def shuffled(cases: list[dict]) -> list[dict]:
    """The order of section 2: sha256 of the project's name in lowercase. If one project has
    both fields, merge_commit_sha comes first, as in section 3."""
    fields = list(CASES)
    return sorted(
        cases,
        key=lambda case: (
            sha256(f"detection-test-2:{case['repository']}".lower().encode()),
            fields.index(case["field"]),
        ),
    )


def wrong_cases(cases: list[dict]) -> list[str]:
    """What does not fit the frozen rules in the parsed labels. Names no project."""
    if any(not re.fullmatch(r"[\w.-]+/[\w.-]+", case["repository"]) for case in cases):
        return ["a repository is not written as owner/name"]
    problems = []
    if (fields := Counter(case["field"] for case in cases)) != CASES:
        return [f"cases for each field: {dict(fields)}, not {CASES}"]
    if len({(case["repository"].lower(), case["field"]) for case in cases}) != len(cases):
        problems.append("a project has two cases of one field")
    if any(case["label"] not in sorting.LABELS for case in cases):
        problems.append("a label is unknown")
    if any(case["label"] != "harmless" and not checked(case) for case in cases):
        problems.append("the owner has not checked every confirmed case and lead")
    harmless = [case for case in shuffled(cases) if case["label"] == "harmless"]
    if not all(checked(case) for case in harmless[:5]):
        problems.append("the owner has not checked the first 5 harmless cases, in shuffled order")
    return problems


@cache
def old_detector(path: Path) -> ModuleType:
    return load("old_detector", path)


def observe(folder: Path, rule: Rule, old_file: Path) -> dict[str, int]:
    """The points each method gives one case. Nothing in the folder is run."""
    old = old_detector(old_file)
    project = old.read_project(folder)
    # The same question as "does detect() give any candidate", without building each record.
    alert = any(old.mocks(project, found.field) for found in old.alerts(project, [rule]))
    points = sorter.points(folder, detector.read_project(folder), rule)
    return {PLAIN: 0, OLD: int(alert), NEW: points}


def ranked(rows: list[dict], method: str) -> list[tuple[int, bool]]:
    """Leads are taken out."""
    return [(r["points"][method], r["label"] == "confirmed") for r in rows if r["label"] != "lead"]


def verdict(rows: list[dict]) -> str:
    if sum(row["label"] == "confirmed" for row in rows) < MINIMUM_CONFIRMED:
        return "too small to tell"
    plain, old, new = (sorting.cases_read(ranked(rows, name)) for name in (PLAIN, OLD, NEW))
    # The small extra keeps a number that is exactly 20% lower from failing on rounding.
    passed = new <= 0.8 * plain + 1e-9 and new < old - 1e-9
    return "passed" if passed else "not shown to be better"


def reading_table(rows: list[dict]) -> list[str]:
    lines = ["| Method | Cases read before every confirmed bug | Average place of a bug |"]
    lines.append("|---|---|---|")
    for method in (PLAIN, OLD, NEW):
        cases = ranked(rows, method)
        numbers = (sorting.cases_read(cases), sorting.average_place(cases))
        cells = ["no bug" if number is None else f"{number:.1f}" for number in numbers]
        lines.append(f"| {method} | {cells[0]} | {cells[1]} |")
    return lines


def alert_table(rows: list[dict]) -> list[str]:
    lines = ["| Counted as an alert | Precision | Recall | F1 | Leads flagged |"]
    lines.append("|---|---|---|---|---|")
    leads = [row for row in rows if row["label"] == "lead"]
    for title, method, least in (
        ("Old detector: any alert", OLD, 1),
        (f"New sorter: {TOP_SCORE} of {TOP_SCORE} points", NEW, TOP_SCORE),
    ):
        cases = ranked(rows, method)
        bugs = sum(bug for _, bug in cases)
        alerts = [bug for points, bug in cases if points >= least]
        right, total = sum(alerts), len(alerts) + bugs
        f1 = f"{2 * right / total:.2f}" if total else "none"
        flagged = sum(row["points"][method] >= least for row in leads)
        lines.append(
            f"| {title} | {right} of {len(alerts)} | {right} of {bugs} | {f1} "
            f"| {flagged} of {len(leads)} |"
        )
    return lines


def report(rows: list[dict], context: dict[str, str]) -> str:
    """Counts only, with no project names."""
    counts = Counter(row["label"] for row in rows)
    by_field = []
    for field in CASES:
        table = reading_table([row for row in rows if row["field"] == field])
        by_field += [f"`{field}` only:", "", *table, ""]
    return f"""# The final test of the sorter

Run once, on projects nobody tuned on, under the frozen rules in `docs/detection-test-2.md`. \
Project names stay private, because some may be live bugs.

**Result: {verdict(rows)}.**

- Cases: {counts["confirmed"]} confirmed, {counts["lead"]} leads, {counts["harmless"]} harmless.
- "Confirmed" means confirmed by reading the code. Nothing ran, so it is not proof of a hidden \
failure.
- To pass, the sorter's main number must be at least 20% lower than plain search's, and lower \
than the old detector's. Fewer than {MINIMUM_CONFIRMED} confirmed cases is too small to tell.
- Sorter: `{SORTER_COMMIT}`. Old detector: `{OLD_COMMIT}`. Python {PYTHON}.
- Labels sha256: `{context["labels"]}`.
- Run at commit `{context["commit"]}` on {context["started"][:10]}.
- After the rules were frozen, and before any test label, the screen was changed to count only \
Python cases. 2 of the 10 searches could not be read to the end.
- The owner checked the labels, then showed them to a reviewer AI for a second look, before this \
run and after the sorter was frozen.
- The first try stopped while it unpacked the projects, before any method ran.

**Main number:** cases a person reads before every confirmed bug is found. Lower is better. \
Leads are taken out.

{"\n".join(reading_table(rows))}

Only for information, never used to pass:

{"\n".join(by_field)}
{"\n".join(alert_table(rows))}
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="an empty folder for archives")
    parser.add_argument("--check", action="store_true", help="say if it is ready, then stop")
    args = parser.parse_args(argv)
    private_out = args.labels.with_name("detection-2-private.json")
    problems = preflight(args.labels, private_out, args.cache)
    old_code = git("show", f"{OLD_COMMIT}:src/auditor/discover/detector.py").stdout
    if sha256(old_code) != OLD_SHA256:
        problems.append("the old detector is not in this copy of the repository")
    cases = []
    if not problems:
        content = args.labels.read_bytes()
        if sha256(content) != LABELS_SHA256:
            problems = ["this is not the final labels file"]
        else:
            cases = json.loads(content)
            problems = wrong_cases(cases)
    if problems:
        return refuse(*problems)
    if args.check:
        print("ready: nothing was downloaded or run")
        return 0

    rules = {
        field: Rule.model_validate_json((ROOT / path).read_bytes()) for field, path in RULES.items()
    }
    folders, failed = download(cases, args.cache)
    if failed:
        kinds = ", ".join(f"{count} x {kind}" for kind, count in sorted(failed.items()))
        print(f"stopped before scoring ({kinds}). Try again with an empty cache.", file=sys.stderr)
        return 3

    details = {
        "labels": LABELS_SHA256,
        "commit": git("rev-parse", "HEAD").stdout.decode().strip(),
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if not reserve(details):
        return refuse("the final test runs only once, and another run was first")
    try:
        rows = score(cases, folders, rules, old_code)
        named = [
            {"repository": case["repository"], "commit": case["commit"], **row}
            for case, row in zip(cases, rows, strict=True)
        ]
        private_out.write_text(json.dumps(named, indent=2) + "\n", encoding="utf-8")
        PUBLIC.write_text(report(rows, details), encoding="utf-8")
    except BaseException as error:  # also when a person stops it
        record(details, f"failed after scoring started: {type(error).__name__}")
        print("failed after scoring started. Do not run it again: tell the owner.", file=sys.stderr)
        raise
    record(details, "finished")
    print(PUBLIC.read_text(encoding="utf-8"))
    return 0


def refuse(*problems: str) -> int:
    for problem in problems:
        print(f"refused: {problem}", file=sys.stderr)
    return 2


def download(cases: list[dict], cache: Path) -> tuple[dict[str, Path], Counter[str]]:
    """Each project once, by the sha256 of its archive. No method has read anything yet.

    The second result counts the kinds of failure over all projects, with no names.
    """
    cache.mkdir(parents=True, exist_ok=True)
    folders: dict[str, Path] = {}
    failed: Counter[str] = Counter()
    sources = {
        case["archive_sha256"]: Source(url=case["archive_url"], sha256=case["archive_sha256"])
        for case in cases
    }
    for number, (digest, source) in enumerate(sources.items(), start=1):
        try:
            folders[digest] = fetch(f"p{number:02d}", source, cache)
        except (OSError, HTTPException, tarfile.TarError, ValueError) as error:
            failed[type(error).__name__] += 1
    return folders, failed


def fetch(name: str, source: Source, cache: Path) -> Path:
    """Get one archive, check its sha256 before opening it, and return its top folder.

    The same as the replay's fetch(), except for a symbolic link that points outside the project:
    it is left out, because no method reads a symbolic link. One name is special. The detectors
    skip a folder that holds pyvenv.cfg, and that check does follow links. So if a link was left
    out and any pyvenv.cfg is a link, directly or through other links, the points could change.
    Such a project is refused.
    """
    archive = cache / f"{name}.tar.gz"
    with urllib.request.urlopen(source.url, timeout=60) as response:
        archive.write_bytes(response.read())
    if sha256(archive.read_bytes()) != source.sha256:
        raise ValueError(f"{name}: not the expected archive")
    left_out = []

    def safe(member: tarfile.TarInfo, folder: str) -> tarfile.TarInfo | None:
        """Python's "data" filter. Everything else that it refuses is still refused."""
        try:
            return tarfile.data_filter(member, folder)
        except (tarfile.AbsoluteLinkError, tarfile.LinkOutsideDestinationError):
            if not member.issym():
                raise
            left_out.append(member)
            return None

    with tarfile.open(archive) as tar:
        tar.extractall(cache / name, filter=safe)
        links = [Path(member.name).name.lower() for member in tar.getmembers() if member.issym()]
    if left_out and "pyvenv.cfg" in links:
        raise VenvLinkError(f"{name}: leaving out a link could change the points")
    (top,) = (cache / name).iterdir()
    return top


class VenvLinkError(ValueError):
    """A pyvenv.cfg is a link, in a project with a link that was left out."""


def score(
    cases: list[dict], folders: dict[str, Path], rules: dict[str, Rule], old_code: bytes
) -> list[dict]:
    """The field, the label and the points of each case."""
    with tempfile.TemporaryDirectory() as temporary:
        # The same depth as in the repository, because the module works out its folder on import.
        old_file = Path(temporary, "src", "auditor", "discover", "detector.py")
        old_file.parent.mkdir(parents=True)
        old_file.write_bytes(old_code)
        with ProcessPoolExecutor() as pool:
            points = pool.map(
                observe,
                [folders[case["archive_sha256"]] for case in cases],
                [rules[case["field"]] for case in cases],
                [old_file] * len(cases),
            )
            return [
                {"field": case["field"], "label": case["label"], "points": given}
                for case, given in zip(cases, points, strict=True)
            ]


if __name__ == "__main__":
    sys.exit(main())
