"""Teach search to say "I don't know": choose each method's cutoff, then test it once.

    uv run python evaluation/retrieval/abstain.py bm25                 # choose the cutoff
    uv run python evaluation/retrieval/abstain.py bm25 --set held-out  # once, at the very end

Methods: bm25 and embeddings. Embeddings need Ollama running on this computer.

Two mistakes are possible:
- a false answer: a question no note explains still gets a note;
- a false abstention: a question a note does explain gets no note.

These rules were written down, with every question, before any score was seen:
- The signal is the best note's score. Search answers if it is at or above the cutoff.
- The cutoff is chosen on the tune set only: the 26 old tune questions, which have an answer,
  and 26 new ones that have none. Every point halfway between two neighbouring best scores is
  tried. The one with the fewest mistakes wins. On a tie the highest wins, because a wrong note
  in a report is worse than no note.
- The held-out set is 26 other questions with no answer and 26 new ones with an answer, one per
  note. It runs once per method.
- A cutoff passes if, on the held-out set, it refuses at least 20 of the 26 questions with no
  answer and loses at most 3 of the 26 with one. If it fails, it is reported as failed and is
  not moved.

The 26 old test questions are never loaded here. Their one run is used up.
Results go to abstention.json.
"""

import argparse
import json
import sys
from itertools import pairwise
from pathlib import Path

import run

from auditor.evidence.search import CUTOFFS, answer, rank_of

RESULTS = Path(__file__).parent / "abstention.json"
METHODS = ("bm25", "embeddings")
MIN_REFUSED, MAX_LOST = 20, 3


def questions(which: str) -> list[dict]:
    """The questions of one set. `note` is None when no note explains the question."""
    new = run.load("abstention_questions.json")
    if which == "tune":
        tune = set(run.load("split.json")["tune"])
        old = run.load("questions.json")["questions"]
        answerable = sorted((q for q in old if q["note"] in tune), key=lambda q: q["id"])
    else:
        answerable = new["answerable"]
    rows = [{k: q[k] for k in ("id", "note", "kind", "text")} for q in answerable]
    return rows + [
        {"id": q["id"], "note": None, "kind": q["group"], "text": q["text"]}
        for q in new["unanswerable"]
        if q["set"] == which
    ]


def score(method: str, which: str, embed=None) -> list[dict]:
    search = run.searcher(method, run.load("notes.json")["notes"], embed)
    rows = []
    for q in questions(which):
        scores = search.scores(q["text"])
        [best] = answer(scores, cutoff=float("-inf"), top=1)
        rank = None if q["note"] is None else rank_of(scores, q["note"])
        rows.append(
            {
                "id": q["id"],
                "kind": q["kind"],
                "note": q["note"],
                "best_note": best,
                "best_score": round(scores[best], 4),
                "rank": rank,
            }
        )
    return rows


def mistakes(rows: list[dict], cutoff: float) -> tuple[int, int]:
    """False answers and false abstentions."""
    answered = [r["note"] is None for r in rows if r["best_score"] >= cutoff]
    return sum(answered), sum(r["note"] is not None for r in rows if r["best_score"] < cutoff)


def choose_cutoff(rows: list[dict]) -> float:
    values = sorted({r["best_score"] for r in rows})
    halfway = [round((a + b) / 2, 5) for a, b in pairwise(values)]
    return min(halfway, key=lambda c: (sum(mistakes(rows, c)), -c))


def summary(rows: list[dict], cutoff: float) -> dict:
    def count(chosen: list[dict], answered: bool) -> str:
        return f"{sum((r['best_score'] >= cutoff) == answered for r in chosen)} of {len(chosen)}"

    groups: dict[str, dict[str, list]] = {"false_answers": {}, "false_abstentions": {}}
    for r in rows:
        name = "false_answers" if r["note"] is None else "false_abstentions"
        groups[name].setdefault("all", []).append(r)
        groups[name].setdefault(r["kind"], []).append(r)
    result = {
        name: {kind: count(chosen, name == "false_answers") for kind, chosen in kinds.items()}
        for name, kinds in groups.items()
    }
    kept = [r for r in rows if r["note"] is not None and r["best_score"] >= cutoff]
    result["right_note_in_top_3_when_answered"] = (
        f"{sum(r['rank'] <= 3 for r in kept)} of {len(kept)}"
    )
    return result


def passes(rows: list[dict], cutoff: float) -> bool:
    false_answers, lost = mistakes(rows, cutoff)
    unanswerable = sum(r["note"] is None for r in rows)
    return unanswerable - false_answers >= MIN_REFUSED and lost <= MAX_LOST


def record(method: str, which: str, results: dict, embed=None) -> dict:
    runs = results.setdefault("runs", [])
    made_by = run.commit()
    if which == "held-out":
        if any((r["method"], r["set"]) == (method, which) for r in runs):
            raise SystemExit(f"{method} has already been run on the held-out set. It runs once.")
        if method not in CUTOFFS:
            raise SystemExit("Choose the cutoff on the tune set and put it in search.py first.")
        if made_by["uncommitted_changes"]:
            raise SystemExit("Commit every change first: this run happens once.")
    settings = run.METHODS[method]
    if "model" in settings:
        settings = {**settings, **run.model_used()}
    rows = score(method, which, embed)
    cutoff = choose_cutoff(rows) if which == "tune" else CUTOFFS[method]
    entry = {
        "method": method,
        "set": which,
        "settings": settings,
        "commit": made_by,
        "cutoff": cutoff,
        "summary": summary(rows, cutoff),
        **({"passed": passes(rows, cutoff)} if which == "held-out" else {}),
        "questions": rows,
    }
    runs[:] = [r for r in runs if (r["method"], r["set"]) != (method, which)] + [entry]
    return entry


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("method", choices=METHODS)
    parser.add_argument("--set", dest="which", choices=("tune", "held-out"), default="tune")
    args = parser.parse_args(argv)
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    entry = record(args.method, args.which, results)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    shown = {k: v for k, v in entry.items() if k != "questions"}
    print(json.dumps(shown, indent=2))
    for row in sorted(entry["questions"], key=lambda r: r["best_score"]):
        print(*row.values(), file=sys.stderr)


if __name__ == "__main__":
    main()
