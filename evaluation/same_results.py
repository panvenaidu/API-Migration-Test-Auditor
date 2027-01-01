"""Check that a new replay gives the saved results again.

    uv run python evaluation/same_results.py evaluation/results/audit/ogayn <new results>

Everything in the records must be the same: the finding, each run's outcome, how often the field
was found, the recorded reason, and the digests of the project, the packages and the image. Three
things may differ, and the last two are printed:

- how long a run took;
- the explaining sentences in a finding's limits, because we may word them better;
- the digest of our own helper files in the container, because the tool may change.

Two empty sides are a failure, because nothing was compared. A project that has nothing to replay
needs --nothing-to-replay, and then both sides must be empty.

This compares what was replayed. It does not compare the alerts that nobody replayed.
"""

import argparse
import sys
from pathlib import Path

from auditor.records import AnyRecord, Finding, Run
from auditor.replay.runner import HELPERS
from auditor.reports.load import by_id, read

MAY_DIFFER = {"duration_seconds", "limits"}
OURS = set(HELPERS)


def records(folder: Path) -> dict[str, AnyRecord]:
    """Runs and findings by id. Without a folder there are none."""
    return by_id(read(folder, (Run, Finding))) if folder.exists() else {}


def differences(saved: AnyRecord, new: AnyRecord) -> tuple[list[str], list[str]]:
    """What must not differ but does, and what only needs a mention."""
    before, after = saved.model_dump(mode="json"), new.model_dump(mode="json")
    problems, notes = [], []
    for name in sorted((before.keys() | after.keys()) - MAY_DIFFER - {"input_digests"}):
        if before.get(name) != after.get(name):
            problems.append(f"{name} was {before.get(name)!r} and is now {after.get(name)!r}")
    if before.get("limits") != after.get("limits"):
        notes.append("the explaining sentences are worded differently")
    old, now = before.get("input_digests", {}), after.get("input_digests", {})
    for name in sorted(old.keys() | now.keys()):
        if old.get(name) != now.get(name):
            both = name in OURS and name in old and name in now
            (notes if both else problems).append(f"another {name} went in")
    return problems, notes


def compare(saved: Path, new: Path, nothing_to_replay: bool = False) -> int:
    before, after = records(saved), records(new)
    for folder, found in ((saved, before), (new, after)):
        if bool(found) == nothing_to_replay:
            what = "has results, but nothing should be replayed" if found else "has no results"
            print(f"{folder}: {what}", file=sys.stderr)
            return 1
    failed = False
    for name in sorted(before.keys() | after.keys()):
        if name not in after:
            problems, notes = ["saved, but this replay did not give it"], []
        elif name not in before:
            problems, notes = ["not saved. Save it after a person has read it"], []
        else:
            problems, notes = differences(before[name], after[name])
        failed = failed or bool(problems)
        for text in problems:
            print(f"{name}: {text}", file=sys.stderr)
        for text in notes:
            print(f"{name}: note: {text}")
    if failed:
        return 1
    print(f"{saved}: all {len(before)} records are the same" if before else "nothing to replay")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that a new replay gives the saved results.")
    parser.add_argument("saved", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--nothing-to-replay", action="store_true", help="both must be empty")
    args = parser.parse_args(argv)
    try:
        return compare(args.saved, args.new, args.nothing_to_replay)
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
