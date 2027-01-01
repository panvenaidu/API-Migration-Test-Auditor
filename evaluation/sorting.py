"""Measure how much a person must read to reach every real bug, on the practice cases.

    uv run python evaluation/sorting.py --labels practice.json --cache /some/empty/folder

The rules are in docs/detection-test-2.md. This script is for practice only. It never reads the
held-out test: any labels file but the frozen practice file is refused before it is parsed or
anything is downloaded. Nothing in a project is run.

The labels file is a list of cases:

    {"repository": "https://github.com/o/r", "commit": "...", "archive_url": "...",
     "archive_sha256": "...", "field": "assignee", "label": "confirmed"}

It prints counts only, so the output holds no project names.
"""

import argparse
import hashlib
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from auditor.discover import detector, sorter
from auditor.records import Rule
from auditor.replay.case import Source, fetch

ROOT = Path(__file__).resolve().parents[1]
PRACTICE_SHA256 = "c58a44f7000e625d62d2203dcfcc101c4f0001a7e2d934b64ca2fbc7e4092f92"
"""The one file this script may read. The final test has its own script."""
LABELS = ("confirmed", "lead", "harmless")

Ranked = list[tuple[int, bool]]
"""For each case: its points, and whether it is a confirmed bug."""


def groups(cases: Ranked) -> list[tuple[int, int, int]]:
    """Cases with the same points, most points first: cases read before, cases, bugs."""
    result, before = [], 0
    for score in sorted({score for score, _ in cases}, reverse=True):
        bugs = [bug for points, bug in cases if points == score]
        result.append((before, len(bugs), sum(bugs)))
        before += len(bugs)
    return result


def cases_read(cases: Ranked) -> float | None:
    """The main number: cases read before every bug is found, averaged over the ties' orders.

    None when there is no bug to find.
    """
    with_bugs = [group for group in groups(cases) if group[2]]
    if not with_bugs:
        return None
    before, size, bugs = with_bugs[-1]
    return before + bugs * (size + 1) / (bugs + 1)


def average_place(cases: Ranked) -> float | None:
    """The average place of a bug in the reading order. 1 is first."""
    found = groups(cases)
    bugs = sum(group[2] for group in found)
    if not bugs:
        return None
    return sum(count * (before + (size + 1) / 2) for before, size, count in found) / bugs


def rule_for(rules: list[Rule], field: str) -> Rule:
    (rule,) = [
        r for r in rules if {detector.field_name(m.field_path) for m in r.matches} == {field}
    ]
    return rule


def methods() -> dict[str, tuple[str, ...] | None]:
    """Each sorter to measure: today's three signals, then one more change at a time."""
    result: dict[str, tuple[str, ...]] = {"Today's signals": ()}
    for count, change in enumerate(sorter.CHANGES, start=1):
        result[f"+ {change}"] = sorter.CHANGES[:count]
    return result


def observe(folder: Path, rule: Rule) -> dict[str, int]:
    """The points each method gives one case."""
    project = detector.read_project(folder)
    # The same question as "does detect() give any candidate", without building each record.
    alert = any(detector.mocks(project, a.field) for a in detector.alerts(project, [rule]))
    return {
        "Plain search": 0,
        "Old detector": int(alert),
        **{
            name: sorter.points(folder, project, rule, changes)
            for name, changes in methods().items()
        },
    }


def table(rows: list[dict]) -> str:
    """Raw numbers for every method. Leads are taken out, as in the final test."""
    judged = [row for row in rows if row["label"] != "lead"]
    counts = ", ".join(f"{sum(r['label'] == label for r in rows)} {label}" for label in LABELS)
    lines = [f"{len(rows)} cases: {counts}.", ""]
    lines += ["| Method | Cases read before every bug | Average place of a bug |", "|---|---|---|"]
    for name in rows[0]["points"] if rows else []:
        ranked = [(row["points"][name], row["label"] == "confirmed") for row in judged]
        numbers = (cases_read(ranked), average_place(ranked))
        cells = ["no bug" if value is None else f"{value:.1f}" for value in numbers]
        lines.append(f"| {name} | {cells[0]} | {cells[1]} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="an empty folder for archives")
    args = parser.parse_args(argv)
    content = args.labels.read_bytes()
    if hashlib.sha256(content).hexdigest() != PRACTICE_SHA256:
        print("refused: this is not the frozen practice file", file=sys.stderr)
        return 2
    cases = json.loads(content)
    if unknown := sorted({str(case.get("label")) for case in cases} - set(LABELS)):
        print(f"unknown labels: {unknown}", file=sys.stderr)
        return 2
    if args.cache.exists() and any(args.cache.iterdir()):
        print(f"{args.cache} must be an empty folder", file=sys.stderr)
        return 2
    args.cache.mkdir(parents=True, exist_ok=True)
    rules = detector.load_rules(detector.RULES)
    folders: dict[str, Path] = {}
    for case in cases:
        digest = case["archive_sha256"]
        if digest not in folders:
            source = Source(url=case["archive_url"], sha256=digest)
            folders[digest] = fetch(f"p{len(folders) + 1:02d}", source, args.cache)
    with ProcessPoolExecutor() as pool:
        points = pool.map(
            observe,
            [folders[case["archive_sha256"]] for case in cases],
            [rule_for(rules, case["field"]) for case in cases],
        )
        rows = [
            {"field": case["field"], "label": case["label"], "points": given}
            for case, given in zip(cases, points, strict=True)
        ]
    print(table(rows))
    for field in sorted({row["field"] for row in rows}):
        print(f"\n`{field}`: {table([row for row in rows if row['field'] == field])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
