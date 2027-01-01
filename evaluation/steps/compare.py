"""Count what is left for a person after plain search, after the detector and after the replay.

    uv run python evaluation/steps/compare.py

It follows the rules in README.md, which were written before this file. It downloads each pinned
project again, checks its digest and reads it. It runs no project code. The replay answers are
copied from the saved records. The table goes to results.md.
"""

import argparse
import statistics
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from auditor.audit.workspace import Audit
from auditor.discover import detector
from auditor.records import Candidate, Finding, Rule, Run, load_record
from auditor.replay.case import Case, Source, fetch

ROOT = Path(__file__).resolve().parents[2]
EVALUATION = ROOT / "evaluation"
RESULTS = Path(__file__).with_name("results.md")
TIMES = 3
"""How often the reading is timed. The middle one counts."""


@dataclass(frozen=True)
class Known:
    """One project version whose test was replayed. affected: a person or a fix settled it."""

    name: str
    affected: bool | None
    """None for a fixed version. It is counted apart."""
    audit: Path | None = None
    case: str | None = None


PROJECTS = [
    Known("croft", True, EVALUATION / "audits/croft-broken"),
    Known("Plotroom", True, EVALUATION / "audits/plotroom-broken"),
    Known("bolens/.github", True, case="bolens-codeql-publish"),
    Known("ARSI", True, case="arsi-native-merge"),
    Known("java-dependency-analyzer", False, EVALUATION / "audits/java-dependency-analyzer"),
    Known("OGAYN", False, EVALUATION / "audits/ogayn"),
    Known("croft, fixed", None, EVALUATION / "audits/croft-fixed"),
    Known("Plotroom, fixed", None, EVALUATION / "audits/plotroom-fixed"),
]
SETTLED = "no_regression_observed"


@dataclass
class Row:
    name: str
    affected: bool | None
    lines: int = 0
    files: int = 0
    candidates: int = 0
    less_likely: int = 0
    answers: list[str] = field(default_factory=list)
    not_replayed: int = 0
    read_seconds: float = 0
    search_seconds: float = 0
    detect_seconds: float = 0
    replay_seconds: list[float] = field(default_factory=list)
    """For each replayed test, its 9 runs added up."""

    @property
    def open(self) -> int:
        """What is left after the replay: tests without "no problem seen", and untested ones."""
        return self.not_replayed + sum(answer != SETTLED for answer in self.answers)


def records(folder: Path, kind: type) -> list:
    found = [load_record(path.read_bytes()) for path in sorted(folder.rglob("*.json"))]
    return [record for record in found if isinstance(record, kind)]


def fake(candidate: Candidate) -> tuple[str, int]:
    """Where the old fake answer stands. It says if two records are about the same one."""
    spot = next(spot for spot in candidate.locations if spot.role == "mock")
    return spot.path, spot.line


def saved(known: Known) -> tuple[Source, str, str, list[Candidate], list[Finding], list[Run]]:
    """The pinned source, and the saved replay records."""
    if known.case:
        case = Case.model_validate_json((ROOT / "cases" / known.case / "linux.json").read_bytes())
        results = EVALUATION / "results/replay" / known.case
        findings = records(results, Finding)
        wanted = {finding.candidate_id for finding in findings}
        tested = [c for c in records(ROOT / "examples", Candidate) if c.id in wanted]
        source, repository, commit = case.sources["base"], tested[0].repository, tested[0].commit
    else:
        audit = Audit.model_validate_json((known.audit / "audit.json").read_bytes())
        inside = known.audit.is_relative_to(EVALUATION)
        results = (
            EVALUATION / "results/audit" / known.audit.name if inside else known.audit / "results"
        )
        findings = records(results, Finding) if results.is_dir() else []
        wanted = {finding.candidate_id for finding in findings}
        folder = known.audit / "candidates"
        tested = [c for c in records(folder, Candidate) if c.id in wanted] if wanted else []
        source, repository, commit = audit.source, audit.repository, audit.commit
    if len(tested) != len(wanted):
        raise ValueError(f"{known.name}: a finding has no candidate")
    return source, repository, commit, tested, findings, records(results, Run) if findings else []


def timed(work) -> tuple[object, float]:
    seconds = []
    for _ in range(TIMES):
        start = time.perf_counter()
        result = work()
        seconds.append(time.perf_counter() - start)
    return result, statistics.median(seconds)


def count(known: Known, rules: list[Rule]) -> Row:
    source, repository, commit, tested, findings, runs = saved(known)
    # A fixed version without an answer is looked at for the change of the version before the fix.
    names = {c.rule_id for c in tested} or {"github-2026-03-10-pull-merge-commit-sha"}
    rules = [rule for rule in rules if rule.id in names]
    row = Row(known.name, known.affected)
    with tempfile.TemporaryDirectory() as folder:
        top = fetch("project", source, Path(folder))
        project, row.read_seconds = timed(lambda: detector.read_project(top))
        hits, row.search_seconds = timed(lambda: detector.baseline(project, rules))
        found, row.detect_seconds = timed(
            lambda: detector.detect(project, rules, repository, commit)
        )
    lines = [hit for some in hits.values() for hit in some]
    row.lines, row.files = len(lines), len({hit.path for hit in lines})
    row.candidates = len(found)
    row.less_likely = sum(map(detector.is_less_likely, found))
    answers = {fake(c): f.observation for c in tested for f in findings if f.candidate_id == c.id}
    known_places = {fake(candidate) for candidate in found}
    if missed := answers.keys() - known_places:
        # A replayed test that the detector does not find would make the steps not comparable.
        print(f"{known.name}: {len(missed)} replayed fake answers are not candidates")
    row.answers = list(answers.values())
    row.not_replayed = len(known_places - answers.keys())
    row.replay_seconds = [
        sum(run.duration_seconds for run in runs if run.candidate_id == finding.candidate_id)
        for finding in findings
    ]
    return row


WORDS = {
    "replay_failed": "failure shown",
    SETTLED: "no problem seen",
    "inconclusive": "inconclusive",
    "unsupported": "not supported",
}


def answered(row: Row) -> str:
    seen = [f"{row.answers.count(name)} {word}" for name, word in WORDS.items()]
    return ", ".join(text for text in seen if not text.startswith("0 ")) or "nothing to replay"


def table(rows: list[Row]) -> list[str]:
    head = [
        (
            "| Project | Affected? | Search: files to open (lines) | Detector: candidates | Replayed tests "
            "| Not replayed | Left for a person after the replay |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    words = {True: "Yes", False: "No", None: "Fixed"}
    for row in rows:
        weak = f" ({row.less_likely} less likely)" if row.less_likely else ""
        head.append(
            f"| {row.name} | {words[row.affected]} | {row.files} ({row.lines}) "
            f"| {row.candidates}{weak} | {answered(row)} | {row.not_replayed} | {row.open} |"
        )
    return head


def summary(rows: list[Row]) -> list[str]:
    yes = [row for row in rows if row.affected]
    no = [row for row in rows if row.affected is False]
    ways = {
        "1. Plain search": (lambda row: row.files, "files"),
        "2. Detector": (lambda row: row.candidates, "candidates"),
        "3. Detector and replay": (lambda row: row.open, "tests or candidates"),
    }
    lines = [
        "| Way | Affected projects kept | Not affected, but still open | Left for a person |",
        "|---|---|---|---|",
    ]
    for name, (left, unit) in ways.items():
        kept, alarms = sum(left(row) > 0 for row in yes), sum(left(row) > 0 for row in no)
        lines.append(
            f"| {name} | {kept} of {len(yes)} | {alarms} of {len(no)} "
            f"| {sum(left(row) for row in [*yes, *no])} {unit} |"
        )
    return lines


def times(rows: list[Row]) -> list[str]:
    lines = [
        "| Project | Read the files | Plain search | Detector |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {row.name} | {row.read_seconds:.2f} | {row.search_seconds:.3f} "
        f"| {row.detect_seconds:.3f} |"
        for row in rows
    ]
    return lines


def replay_times(rows: list[Row]) -> list[str]:
    """One project may have two replayed tests. Their times are never averaged."""
    lines = [
        "| Project | Each replayed test: its 9 runs together | All replayed tests of the project |",
        "|---|---|---|",
    ]
    for row in rows:
        if row.replay_seconds:
            each = " and ".join(f"{seconds:.2f}" for seconds in row.replay_seconds)
            lines.append(f"| {row.name} | {each} | {sum(row.replay_seconds):.2f} |")
    every = [seconds for row in rows for seconds in row.replay_seconds]
    lines += ["", f"The shortest test took {min(every):.2f} seconds, the longest {max(every):.2f}."]
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.parse_args(argv)
    rules = detector.load_rules(ROOT / "rules/github")
    rows = [count(known, rules) for known in PROJECTS]
    main_rows = [row for row in rows if row.affected is not None]
    fixed = [row for row in rows if row.affected is None]
    text = [
        "# What each step leaves for a person: the counts",
        "",
        (
            "Written by `compare.py`, under the rules in [README.md](README.md). Known projects, picked "
            "by hand. **Not an accuracy score.**"
        ),
        "",
        *summary(main_rows),
        "",
        "## Each project",
        "",
        *table(main_rows),
        "",
        "## The fixed versions, counted apart",
        "",
        *table(fixed),
        "",
        "## Machine time in seconds",
        "",
        (
            f"Reading, search and detector: the middle of {TIMES} tries on one computer. No time here "
            "is a person's time."
        ),
        "",
        *times(rows),
        "",
        "## Replay time in seconds",
        "",
        (
            "Added up from the saved records of GitHub's computer. Each run counts from the start of its "
            "container until it is gone. Not in these numbers, because no record holds them: "
            "downloading, installing packages, and the check of the container before each step."
        ),
        "",
        *replay_times(rows),
        "",
    ]
    RESULTS.write_text("\n".join(text), encoding="utf-8")
    print(RESULTS.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
