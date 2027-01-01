"""Split the change notes into tune and test halves, before any search code exists.

The split is stratified so both halves get the same kinds of notes:
- empty: notes with no text beyond the title (7 notes, 3 go to tune);
- large: notes with 40 or more endpoints, whose endpoint lists dominate their text
  (4 notes, 2 go to tune);
- other: the rest (15 notes, 8 go to tune). Notes 1 (rate) and 22 (merge_commit_sha) are
  always tune, because the project's two rules were built from them.

Inside each group, notes are ordered by sha256 of "<seed>:<number>". Unlike random.sample,
that order never changes with the Python version. Anyone can re-run this and get the same
split:

    uv run python evaluation/retrieval/split.py
"""

import hashlib
import json
from pathlib import Path

FOLDER = Path(__file__).parent
SEED = 20260106
ALWAYS_TUNE = (1, 22)
LARGE = 40
TUNE_PER_GROUP = {"empty": 3, "large": 2, "other": 8}


def group(note: dict) -> str:
    if not note["body"]:
        return "empty"
    return "large" if len(note["endpoints"]) >= LARGE else "other"


def order(number: int) -> str:
    return hashlib.sha256(f"{SEED}:{number}".encode()).hexdigest()


def split(notes: list[dict]) -> dict[str, list[int]]:
    tune: list[int] = []
    for name, size in TUNE_PER_GROUP.items():
        members = [note["number"] for note in notes if group(note) == name]
        forced = [number for number in ALWAYS_TUNE if number in members]
        rest = sorted((n for n in members if n not in forced), key=order)
        tune += forced + rest[: size - len(forced)]
    numbers = {note["number"] for note in notes}
    return {"tune": sorted(tune), "test": sorted(numbers - set(tune))}


def main() -> None:
    notes = json.loads((FOLDER / "notes.json").read_text(encoding="utf-8"))["notes"]
    result = {"seed": SEED, **split(notes)}
    (FOLDER / "split.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
