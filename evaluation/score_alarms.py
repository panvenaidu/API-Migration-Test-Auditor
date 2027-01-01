"""The one-time third test: does the "less likely" group hold harmless cases and no confirmed one?

    uv run --python 3.14.6 python -I evaluation/score_alarms.py \\
        --labels /path/outside/the/repo/test-3.json --cache /some/empty/folder \\
        [--saved /folder/with/archives] [--check]

The rules are in docs/detection-test-3.md. --check says if everything is ready, and stops before
it downloads or runs anything. --saved is a folder with copies of the archives, each named after its
sha256, as in <sha256>.tar.gz. They must be real files, not links. A project may be gone from GitHub on the day of the test. A copy is
used when there is one, and must have the right sha256. The other archives are downloaded.

The labels file is private and stays outside this repository, because some of its projects may
have live bugs:

    {"commit": "the commit of this repository that has_alert.py ran at",
     "walk": {"projects": 700, "left_out": 1, "too_large": 30, "not_unpacked": 0, "gone": 1,
              "read": 668, "no_alert": 640},
     "cases": [{"repository": "o/r", "commit": "...", "archive_url": "...",
                "archive_sha256": "...", "field": "assignee", "label": "confirmed",
                "change": "crash", "checked_by_owner": true}]}

"change" says what a confirmed case does without the field. Other cases do not have it.

The safeguards are the ones of evaluation/score_sorting.py: nothing private inside the repository,
the labels are opened only after every other check, downloads may be tried again, and the one
attempt is written down just before scoring. Every later run is refused, also when this one fails.
Do not delete that file to try again.

Use a new clone for the run, and leave it alone until the end. If its code changes on the way, the
script stops.

Nothing in a project is run.
"""

import argparse
import importlib.util
import json
import os
import platform
import re
import stat
import sys
import tarfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import BinaryIO

from auditor import archives
from auditor.discover import detector
from auditor.records import Rule
from auditor.replay.case import Source

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "evaluation" / "results" / "detection-3.md"

LABELS_SHA256: str | None = "797285eb19f95d2743d0824997070f2a16237054e8946de20e889cb663dfcab0"
"""The final labels, 30 cases. Final on 26 December 2026, before the check ran on any of them."""
FREEZE_COMMIT: str | None = "24062005383959ba45eabb7d668339794ea4a10a"
"""The commit that merged the rules (PR 41). has_alert.py must have run at exactly this commit."""

ARCHIVE = "https://codeload.github.com/{repository}/tar.gz/{commit}"
"""Where the saved list gets every project from."""
CASES = {"merge_commit_sha": 20, "assignee": 10}
MOST_PROJECTS = 2000
LARGEST = 500_000_000
"""Most bytes of an archive, and of its files after unpacking. The cases were collected with it."""
MOST_ENTRIES = 2_000_000
"""Only against endless archives. The collection had no such limit, so this one is far away."""
MINIMUM = {"confirmed": 5, "harmless": 10}
CHECKED_HARMLESS = 5
LABELS = ("confirmed", "lead", "harmless")
CHANGES = ("crash", "different result", "lost safety check", "slower fallback")
NEEDED = ("repository", "commit", "archive_url", "archive_sha256", "field", "label")
WALK = ("projects", "left_out", "too_large", "not_unpacked", "gone", "read", "no_alert")
SKIPPED = ("left_out", "too_large", "not_unpacked", "gone")


def load(name: str) -> ModuleType:
    """Import a script of this folder. python -I does not look here."""
    spec = importlib.util.spec_from_file_location(name, ROOT / "evaluation" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


screen = load("has_alert")
"""How the cases were found. It also knows which files are frozen."""
once = load("score_sorting")
"""The second test's script. Only its one-time lock and some small helpers are used here."""


def attempt_file() -> Path:
    return once.ATTEMPTS / f"third-test-{LABELS_SHA256}.json"


def open_copy(path: Path) -> BinaryIO:
    """Open a saved archive, if it is a real file. Opening or reading anything else, such as a pipe
    or a device, could wait forever. The second check is on the opened file, in case it was swapped
    after the first one."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        raise archives.ArchiveError(f"{path.name}: a saved copy must be a real file")
    number = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if not stat.S_ISREG(os.fstat(number).st_mode):
        os.close(number)
        raise archives.ArchiveError(f"{path.name}: a saved copy must be a real file")
    return os.fdopen(number, "rb")


def fetch(name: str, source: Source, cache: Path, saved: Path | None = None) -> Path:
    """The fetch() of the second test, which the collection used, but with limits that hold while
    the bytes arrive. It keeps, leaves out and refuses the same things. A copy in the folder saved
    is used instead of a download, with the same checks."""
    archive, links = cache / f"{name}.tar.gz", []
    own = saved / f"{source.sha256}.tar.gz" if saved else None

    def keep(member: tarfile.TarInfo, folder: str) -> tarfile.TarInfo | None:
        if member.issym():
            links.append(Path(member.name).name.lower())
        return archives.without_outside_links(member, folder)

    if own and os.path.lexists(own):
        with open_copy(own) as file:
            archives.save(file, own.name, archive, source.sha256, LARGEST)
    else:
        archives.download(source.url, archive, source.sha256, LARGEST)
    left_out = archives.unpack(archive, cache / name, keep, LARGEST, MOST_ENTRIES)
    if left_out and "pyvenv.cfg" in links:
        raise once.VenvLinkError(f"{name}: leaving out a link could change what is read")
    return archives.top_folder(cache / name)


def download(
    cases: list[dict], cache: Path, saved: Path | None
) -> tuple[dict[str, Path], Counter[str]]:
    """Each project once, by the sha256 of its archive. Nothing has read any project yet.

    The second result counts the kinds of failure over all projects, with no names.
    """
    cache.mkdir(parents=True, exist_ok=True)
    folders: dict[str, Path] = {}
    failed: Counter[str] = Counter()
    sources = {case["archive_sha256"]: case["archive_url"] for case in cases}
    for number, (digest, url) in enumerate(sources.items(), start=1):
        try:
            source = Source(url=url, sha256=digest)
            folders[digest] = fetch(f"p{number:02d}", source, cache, saved)
        except (OSError, ValueError) as error:
            failed[type(error).__name__] += 1
    return folders, failed


once.attempt_file = attempt_file  # The lock of this test, not the one of the second test.


def head() -> str | None:
    """The full id of the commit that is checked out here. None when Git cannot say."""
    result = once.git("rev-parse", "--verify", "HEAD")
    commit = result.stdout.decode(errors="replace").strip()
    return commit if result.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", commit) else None


def wrong_checkout() -> list[str]:
    """Why this folder is not a clean checkout. An answer that Git could not give is a reason."""
    top = once.git("rev-parse", "--show-toplevel")
    folder = top.stdout.decode(errors="replace").strip()
    if top.returncode or not folder or Path(folder).resolve() != ROOT.resolve():
        return ["this folder is not a checkout of the repository"]
    status = once.git("status", "--porcelain", "--untracked-files=normal")
    if status.returncode:
        return ["Git could not say if this copy has changes"]
    if status.stdout.strip():
        return ["this copy of the repository has changes that are not committed"]
    return [] if head() else ["Git could not name the commit of this copy"]


def changed(start: str | None) -> bool:
    """Whether this copy is not the one that the run started with. New processes load the code
    again from the disk, so a change would score with other code."""
    return head() != start or bool(screen.not_frozen()) or bool(wrong_checkout())


def preflight(labels: Path, private_out: Path, cache: Path, saved: Path | None = None) -> list[str]:
    """Every reason not to run, found without opening the labels. Empty means go on."""
    problems = screen.not_frozen()
    private = [path for path in (labels, private_out, cache, saved) if path]
    if FREEZE_COMMIT is None:
        problems.append("FREEZE_COMMIT is not set")
    if LABELS_SHA256 is None:
        problems.append("LABELS_SHA256 is not set: the labels are not final yet")
    elif os.path.lexists(attempt_file()):
        problems.append(f"the test runs only once, and an attempt is in {attempt_file()}")
    if platform.python_version() != screen.PYTHON:
        problems.append(f"Python is {platform.python_version()}, not {screen.PYTHON}")
    if any(path.resolve().is_relative_to(ROOT) for path in private):
        problems.append(
            "the labels, the output, the cache and the copies must be outside this folder"
        )
    if saved and not saved.is_dir():
        problems.append("the folder with the saved archives does not exist")
    if not labels.is_file():
        problems.append("the labels file does not exist")
    if cache.exists() and (not cache.is_dir() or any(cache.iterdir())):
        problems.append("the cache must be an empty folder")
    if PUBLIC.exists() or private_out.exists():
        problems.append("a result exists: the test runs only once")
    return problems + wrong_checkout()


def wrong_walk(walk: dict[str, int], cases: list[dict]) -> list[str]:
    """What does not add up in the counts of the walk, or in when it stopped."""
    if set(walk) != set(WALK) or any(type(n) is not int or n < 0 for n in walk.values()):
        return ["the walk does not have exactly the counts it needs"]
    problems = []
    if walk["projects"] != walk["read"] + sum(walk[kind] for kind in SKIPPED):
        problems.append("the counts of the walk do not add up")
    if walk["no_alert"] + len({case["repository"].lower() for case in cases}) > walk["read"]:
        problems.append("the walk has more projects than it read")
    if walk["projects"] > MOST_PROJECTS:
        problems.append(f"the walk went past {MOST_PROJECTS} projects")
    fields = Counter(case["field"] for case in cases)
    if any(count > CASES.get(field, 0) for field, count in fields.items()):
        problems.append(f"cases for each field: {dict(fields)}, more than {CASES}")
    elif fields != CASES and walk["projects"] != MOST_PROJECTS:
        problems.append(f"cases for each field: {dict(fields)}, but the walk stopped early")
    return problems


def wrong_sources(cases: list[dict]) -> list[str]:
    """What does not fit in where the cases come from. Each project has one commit and one archive,
    also when both of its fields are cases, and no two projects share an archive."""
    if any(not isinstance(case.get(name), str) for case in cases for name in NEEDED):
        return ["a case does not have everything it needs"]
    if any(not re.fullmatch(r"[\w.-]+/[\w.-]+", case["repository"]) for case in cases):
        return ["a repository is not written as owner/name"]
    problems = []
    # A repository can use sha1 or sha256 for its commits.
    if any(not re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", case["commit"]) for case in cases):
        problems.append("a commit is not a full id")
    if any(not re.fullmatch(r"[0-9a-f]{64}", case["archive_sha256"]) for case in cases):
        problems.append("an archive has no full sha256")
    if any(case["archive_url"] != ARCHIVE.format(**case) for case in cases):
        problems.append("an archive is not the one of its project and commit")
    snapshots = {
        (case["repository"].lower(), case["commit"], case["archive_sha256"]) for case in cases
    }
    if len({repository for repository, _, _ in snapshots}) != len(snapshots):
        problems.append("a project has two commits or two archives")
    if len({digest for _, _, digest in snapshots}) != len(snapshots):
        problems.append("two cases share an archive, but not the project and the commit")
    return problems


def wrong_labels(data: dict) -> list[str]:
    """What does not fit the frozen rules in the parsed labels. Names no project."""
    kinds = {"commit": str, "walk": dict, "cases": list}
    if type(data) is not dict or any(type(data.get(key)) is not kinds[key] for key in kinds):
        return ["the labels file does not have the commit, the walk and the cases"]
    cases = data["cases"]
    if any(type(case) is not dict for case in cases):
        return ["a case does not have everything it needs"]
    if problems := wrong_sources(cases):
        return problems
    problems = wrong_walk(data["walk"], cases)
    if data["commit"] != FREEZE_COMMIT:
        problems.append("the cases were not found at the commit that froze the rules")
    if len({(case["repository"].lower(), case["field"]) for case in cases}) != len(cases):
        problems.append("a project has two cases of one field")
    if any(case["label"] not in LABELS for case in cases):
        problems.append("a label is unknown")
    if any(
        case.get("change") not in (CHANGES if case["label"] == "confirmed" else (None,))
        for case in cases
    ):
        problems.append("a confirmed case has no known kind of change, or another case has one")
    if any(case["label"] != "harmless" and not once.checked(case) for case in cases):
        problems.append("the owner has not checked every confirmed case and lead")
    if any(case["field"] not in CASES for case in cases):
        return problems
    harmless = [case for case in once.shuffled(cases) if case["label"] == "harmless"]
    if not all(once.checked(case) for case in harmless[:CHECKED_HARMLESS]):
        problems.append("the owner has not checked the first 5 harmless cases, in shuffled order")
    return problems


def has_alert(folder: Path, field: str) -> bool:
    return screen.alerts(folder)[field]


def is_likely(folder: Path, field: str) -> bool:
    """The group that a person would see this case in. Nothing in the folder is run."""
    rule = Rule.model_validate_json((ROOT / screen.RULES[field]).read_bytes())
    candidates = detector.detect(
        detector.read_project(folder), [rule], "https://example.com/project", "0" * 40
    )
    return any(not detector.is_less_likely(candidate) for candidate in candidates)


def each(function, cases: list[dict], folders: dict[str, Path]) -> list[bool]:
    with ProcessPoolExecutor() as pool:
        paths = [folders[case["archive_sha256"]] for case in cases]
        return list(pool.map(function, paths, [case["field"] for case in cases]))


def moved(rows: list[dict], label: str) -> tuple[int, int]:
    """Cases with this label that are in "less likely", and all cases with it."""
    likely = [row["likely"] for row in rows if row["label"] == label]
    return likely.count(False), len(likely)


def verdict(rows: list[dict]) -> str:
    """The first line that fits, as in section 4 of the rules."""
    (bugs_moved, bugs), (harmless_moved, harmless) = (
        moved(rows, label) for label in ("confirmed", "harmless")
    )
    if bugs_moved:
        return "not passed"
    if bugs < MINIMUM["confirmed"] or harmless < MINIMUM["harmless"]:
        return "too small to tell"
    return "passed" if 3 * harmless_moved >= harmless else "not passed"


MEANING = {
    "passed": "The check stays in the detector.",
    "not passed": "The check is taken out of the detector again.",
    "too small to tell": "The check stays, marked as unproven. Nothing is claimed.",
}


def results_table(rows: list[dict]) -> list[str]:
    titles = ["Cases", *(f"{label} moved down" for label in ("Confirmed", "Harmless", "Leads"))]
    titles += ["Confirmed, of all cases", "Confirmed, of the likely ones"]
    lines = [f"| {' | '.join(titles)} |", "|---|---|---|---|---|---|"]
    for title, field in (("All", None), *((f"`{field}`", field) for field in CASES)):
        some = [row for row in rows if field in (None, row["field"])]
        cells = ["{} of {}".format(*moved(some, label)) for label in ("confirmed", "harmless")]
        cells.append("{} of {}".format(*moved(some, "lead")))
        for judged in (
            [row for row in some if row["label"] != "lead"],
            [row for row in some if row["label"] != "lead" and row["likely"]],
        ):
            right = sum(row["label"] == "confirmed" for row in judged)
            cells.append(f"{right} of {len(judged)}")
        lines.append(f"| {title} | {' | '.join(cells)} |")
    return lines


def report(rows: list[dict], walk: dict[str, int], context: dict[str, str]) -> str:
    """Counts only, with no project names."""
    counts = Counter(row["label"] for row in rows)
    kinds = Counter(row["change"] for row in rows if row["label"] == "confirmed")
    result = verdict(rows)
    return f"""# The third detection test: the "less likely" group

Run once, on projects nobody tuned on, under the frozen rules in `docs/detection-test-3.md`. \
Project names stay private, because some may be live bugs.

**Result: {result}.** {MEANING[result]}

- Cases: {counts["confirmed"]} confirmed, {counts["lead"]} leads, {counts["harmless"]} harmless. \
A case is one project and one field where the detector alerts.
- "Confirmed" means confirmed by reading the code. Nothing ran, so it is not proof of a hidden \
failure.
- The test counts cases that move to "less likely". It does not count single alarms, and no \
alarm is removed.
- To pass, no confirmed case may move down, and at least 1 in 3 harmless cases must. With fewer \
than {MINIMUM["confirmed"]} confirmed or {MINIMUM["harmless"]} harmless cases it is too small to \
tell, unless a confirmed case moved down.
- Labels sha256: `{context["labels"]}`.
- Cases found with the detector of commit `{FREEZE_COMMIT}`. Python {screen.PYTHON}.
- Run at commit `{context["commit"]}` on {context["started"][:10]}.

{"\n".join(results_table(rows))}

Leads are not in the last two columns, and never decide the result.

**What the confirmed cases do without the field:** \
{", ".join(f"{change} {kinds[change]}" for change in CHANGES)}.

**How the cases were found:** {walk["projects"]} projects of the saved list, from number 525 on. \
{walk["left_out"]} left out by the rules, {walk["too_large"]} too large, \
{walk["not_unpacked"]} could not be unpacked, {walk["gone"]} gone from GitHub, {walk["read"]} read. \
{walk["no_alert"]} of those had no alert.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="an empty folder for archives")
    parser.add_argument("--saved", type=Path, help="a folder with copies of the archives")
    parser.add_argument("--check", action="store_true", help="say if it is ready, then stop")
    args = parser.parse_args(argv)
    private_out = args.labels.with_name("detection-3-private.json")
    start = head()
    if problems := preflight(args.labels, private_out, args.cache, args.saved):
        return once.refuse(*problems)
    content = args.labels.read_bytes()
    if once.sha256(content) != LABELS_SHA256:
        return once.refuse("this is not the final labels file")
    data = json.loads(content)
    if problems := wrong_labels(data):
        return once.refuse(*problems)
    if args.check:
        print("ready: nothing was downloaded or run")
        return 0

    cases = data["cases"]
    folders, failed = download(cases, args.cache, args.saved)
    if failed:
        kinds = ", ".join(f"{count} x {kind}" for kind, count in sorted(failed.items()))
        print(f"stopped before scoring ({kinds}). Try again with an empty cache.", file=sys.stderr)
        return 3
    if changed(start):
        return once.refuse("this copy of the repository changed during the downloads")
    # Every case was found because it has an alert. This shows no group.
    if missing := each(has_alert, cases, folders).count(False):
        print(f"stopped before scoring: {missing} cases have no alert", file=sys.stderr)
        return 3
    if changed(start):
        return once.refuse("this copy of the repository changed before scoring")

    details = {
        "labels": LABELS_SHA256,
        "commit": start,
        "started": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    if not once.reserve(details):
        return once.refuse("the test runs only once, and another run was first")
    try:
        rows = [
            {"field": case["field"], "label": case["label"], "change": case.get("change")}
            | {"likely": likely}
            for case, likely in zip(cases, each(is_likely, cases, folders), strict=True)
        ]
        if changed(start):  # no result is written yet, so the copy must still be clean
            raise RuntimeError("the code changed during scoring, so this is not a result")
        named = [
            {"repository": case["repository"], "commit": case["commit"], **row}
            for case, row in zip(cases, rows, strict=True)
        ]
        private_out.write_text(json.dumps(named, indent=2) + "\n", encoding="utf-8")
        PUBLIC.write_text(report(rows, data["walk"], details), encoding="utf-8")
    except BaseException as error:  # also when a person stops it
        once.record(details, f"failed after scoring started: {type(error).__name__}")
        print("failed after scoring started. Do not run it again: tell the owner.", file=sys.stderr)
        raise
    once.record(details, "finished")
    print(PUBLIC.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
