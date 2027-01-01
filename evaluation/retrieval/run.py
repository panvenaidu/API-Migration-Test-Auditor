"""Run one search method on one half of the frozen questions and save every question's rank.

    uv run python evaluation/retrieval/run.py bm25            # tune questions
    uv run python evaluation/retrieval/run.py bm25 --set test # once, at the very end

Methods: bm25, bm25-chunks, embeddings, hybrid. The last two need Ollama running on this
computer with the model pulled (`ollama pull embeddinggemma`).

Results go to results.json, one entry per method and half. Re-running a method on the tune
half replaces its entry. The test half may be run only once per method: a second run is
refused, so the test numbers can never be tuned.

Metrics, reported for exact and plain questions apart and together:
- Recall@3: how many questions have their right note in the top 3, as "x of n";
- MRR: the average of 1 / rank of the right note among all 26.
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

from auditor.evidence.search import (
    BM25,
    ChunkedBM25,
    Embeddings,
    Hybrid,
    note_text,
    ollama,
    ollama_embed,
    rank_of,
)

FOLDER = Path(__file__).parent
RESULTS = FOLDER / "results.json"
MODEL = "embeddinggemma:latest"
BM25_SETTINGS = {"k1": 1.5, "b": 0.75}
METHODS = {
    "bm25": {**BM25_SETTINGS, "unit": "whole note"},
    "bm25-chunks": {**BM25_SETTINGS, "unit": "title + words", "size": 50, "overlap": 25},
    "embeddings": {"model": MODEL, "unit": "whole note", "similarity": "cosine"},
    "hybrid": {"fuses": ["bm25", "embeddings"], "model": MODEL, "k": 60},
}


def load(name: str) -> dict:
    return json.loads((FOLDER / name).read_text(encoding="utf-8"))


def searcher(method: str, notes: list[dict], embed=None):
    settings = METHODS[method]
    if method == "bm25":
        texts = {n["number"]: note_text(n) for n in notes}
        return BM25(texts, settings["k1"], settings["b"])
    if method == "bm25-chunks":
        return ChunkedBM25(
            notes, settings["size"], settings["overlap"], settings["k1"], settings["b"]
        )
    if method == "embeddings":
        return Embeddings(notes, embed or ollama_embed(MODEL))
    if method == "hybrid":
        parts = [searcher(name, notes, embed) for name in settings["fuses"]]
        return Hybrid(*parts, settings["k"])
    raise ValueError(f"unknown method {method}")


def ranks(method: str, half: str, embed=None) -> list[dict]:
    chosen = set(load("split.json")[half])
    questions = [q for q in load("questions.json")["questions"] if q["note"] in chosen]
    search = searcher(method, load("notes.json")["notes"], embed)
    return [
        {**q, "rank": rank_of(search.scores(q["text"]), q["note"])}
        for q in sorted(questions, key=lambda q: q["id"])
    ]


def model_used() -> dict:
    """Which exact model answered, so the run can be repeated."""
    found = [m for m in ollama("tags")["models"] if m["name"] == MODEL]
    if not found:
        raise SystemExit(f"{MODEL} is not installed. Run: ollama pull embeddinggemma")
    return {"digest": found[0]["digest"], "ollama_version": ollama("version")["version"]}


def summary(rows: list[dict]) -> dict:
    result = {}
    for kind in ("exact", "plain", "all"):
        chosen = [r for r in rows if kind == "all" or r["kind"] == kind]
        result[kind] = {
            "recall_at_3": sum(r["rank"] <= 3 for r in chosen),
            "of": len(chosen),
            "mrr": round(sum(1 / r["rank"] for r in chosen) / len(chosen), 3),
        }
    return result


def commit() -> dict:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], check=True, capture_output=True, text=True
        ).stdout.strip()

    return {"sha": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "-s"))}


def record(method: str, half: str, results: dict) -> dict:
    runs = results.setdefault("runs", [])
    if half == "test" and any(r["method"] == method and r["set"] == "test" for r in runs):
        raise SystemExit(f"{method} has already been run on the test questions. It runs once.")
    made_by = commit()
    if half == "test" and made_by["uncommitted_changes"]:
        raise SystemExit(
            "Commit every change first: a test run happens once and must be traceable."
        )
    settings = METHODS[method]
    if "model" in settings:
        settings = {**settings, **model_used()}
    rows = ranks(method, half)
    entry = {
        "method": method,
        "set": half,
        "settings": settings,
        "commit": made_by,
        "summary": summary(rows),
        "questions": [{k: r[k] for k in ("id", "note", "kind", "rank")} for r in rows],
    }
    runs[:] = [r for r in runs if (r["method"], r["set"]) != (method, half)] + [entry]
    return entry


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("method", choices=sorted(METHODS))
    parser.add_argument("--set", dest="half", choices=("tune", "test"), default="tune")
    args = parser.parse_args(argv)
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    entry = record(args.method, args.half, results)
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    for kind, s in entry["summary"].items():
        print(f"{kind:5}  Recall@3 {s['recall_at_3']} of {s['of']}  MRR {s['mrr']}")
    for row in entry["questions"]:
        print(f"{row['id']}  rank {row['rank']}", file=sys.stderr)


if __name__ == "__main__":
    main()
