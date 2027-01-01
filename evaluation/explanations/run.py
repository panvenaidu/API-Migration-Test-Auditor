"""Write the fixed text, or what the AI model adds to it, for one set of saved results.

    uv run python evaluation/explanations/run.py template --set practice
    uv run python evaluation/explanations/run.py model --set practice   # needs Ollama
    uv run python evaluation/explanations/run.py model --set test       # once, at the very end

Each method runs once on the test set, also if that run fails. Before it reads a case it leaves a
file such as test-model.started, which stays. A saved result is never written over.

The rules and the pass mark are in README.md. The code lines are read from each project's pinned
commit on GitHub. Nothing of a project is run, and its code is not saved here, only a digest.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import urllib.request
from dataclasses import replace
from functools import cache
from pathlib import Path
from urllib.parse import quote

from auditor.evidence import local_model
from auditor.evidence.explain import Read, gather, problems, template, the_field
from auditor.evidence.notes import Corpus, saved_notes
from auditor.evidence.search import ollama
from auditor.records import SourceLocation
from auditor.reports.load import CaseResult, load

FOLDER = Path(__file__).parent
EVALUATION = FOLDER.parent
RULES = EVALUATION.parent / "rules/github"
AUDITS = EVALUATION / "results/audit"
REPLAYS = EVALUATION / "results/replay"

# name: (results, candidates). A Plotroom test number is its candidate number.
SETS = {
    "practice": {
        f"plotroom-{version}-{number}": (
            AUDITS
            / f"plotroom-{version}/plotroom-github-2026-03-10-pull-merge-commit-sha-{number}",
            EVALUATION / f"audits/plotroom-{version}/candidates",
        )
        for version in ("broken", "fixed")
        for number in (11, 15)
    },
    "test": {
        "arsi": (REPLAYS / "arsi-native-merge", EVALUATION.parent / "examples"),
        "bolens": (REPLAYS / "bolens-codeql-publish", EVALUATION.parent / "examples"),
        **{
            name: (AUDITS / name, EVALUATION / f"audits/{name}/candidates")
            for name in ("croft-broken", "java-dependency-analyzer", "ogayn")
        },
    },
}

MORE_LINES = [
    ("src/plotroom/core/pulls.py", 44),
    ("src/plotroom/core/merge_controller.py", 136),
    ("src/plotroom/core/github.py", 196),
    ("src/plotroom/core/unit_of_work.py", 296),
    ("src/plotroom/adapters/github/__init__.py", 262),
    ("src/plotroom/adapters/github/read.py", 507),
    ("src/plotroom/adapters/github/details.py", 959),
    ("scripts/github_fixture_atomic_update.py", 444),
]


@cache
def download(url: str) -> str:
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read().decode("utf-8")


def reader(case: CaseResult) -> Read:
    base = case.candidate.repository.replace("https://github.com/", "")
    root = f"https://raw.githubusercontent.com/{base}/{case.candidate.commit}"
    return lambda path: download(f"{root}/{quote(path)}")


def cases(which: str) -> dict[str, CaseResult]:
    found = {}
    for name, (results, candidates) in SETS[which].items():
        (found[name],) = load(results, candidates, RULES)
    if which == "practice":
        # All 4 results name the same app line. More lines of the same project give more practice.
        base = found["plotroom-broken-15"]
        for path, line in MORE_LINES:
            others = [spot for spot in base.candidate.locations if spot.role != "field_read"]
            spot = SourceLocation(role="field_read", path=path, line=line)
            candidate = base.candidate.model_copy(update={"locations": [*others, spot]})
            found[f"{path}:{line}"] = replace(base, candidate=candidate)
    return found


def explain(method: str, case: CaseResult, corpus: Corpus, ask=ollama) -> dict:
    items = gather(case, corpus, reader(case))
    evidence = json.dumps([item.model_dump() for item in items], ensure_ascii=False)
    row: dict = {"evidence_sha256": hashlib.sha256(evidence.encode()).hexdigest()}
    told = template(case, items)
    if wrong := problems(told, items):
        raise SystemExit(f"{case.finding.id}: the template fails its own check: {wrong}")
    if method == "template":
        return {**row, "sentences": [sentence.model_dump() for sentence in told]}
    app = next(item for item in items if item.key == "app")
    written = local_model.describe(the_field(case.rule), app, ask)
    row["refused_because"] = problems([*told, *written], items)
    row["used"] = local_model.add(told, written, items) != told
    return {**row, "added": [sentence.model_dump() for sentence in written]}


def commit() -> dict:
    """The code that makes a result, as evaluation/retrieval/run.py records it."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], check=True, capture_output=True, text=True, cwd=Path(__file__).parent
        ).stdout.strip()

    return {"sha": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "-s"))}


def reserve(started: Path, made_by: dict) -> bool:
    """Take the only attempt at the test set. False when it was already taken.

    Of two runs at the same moment, only one can create the file. It stays after an error or
    Ctrl-C, because the cases may have been read by then. Commit it together with the result.
    """
    try:
        file = started.open("x", encoding="utf-8")
    except FileExistsError:
        return False
    with file:
        file.write(json.dumps(made_by) + "\n")
        file.flush()
        os.fsync(file.fileno())
    return True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("method", choices=("template", "model"))
    parser.add_argument("--set", choices=SETS, default="practice", dest="which")
    args = parser.parse_args(argv)
    out = FOLDER / f"{args.which}-{args.method}.json"
    if args.which == "test" and os.path.lexists(out):
        print(f"{out.name} exists. The test set was already run. It runs once.", file=sys.stderr)
        return 1
    made_by = commit()
    if args.which == "test" and made_by["uncommitted_changes"]:
        print("Commit every change first: a test run must be traceable.", file=sys.stderr)
        return 1
    corpus = saved_notes()
    settings = local_model.settings() if args.method == "model" else {}
    # Nothing before this line reads a case or asks the model to write.
    started = out.with_suffix(".started")
    if args.which == "test" and not reserve(started, made_by):
        print(f"{started.name} exists. The one test run was already started.", file=sys.stderr)
        return 1
    rows = {}
    for name, case in cases(args.which).items():
        rows[name] = {"verdict": case.finding.observation, **explain(args.method, case, corpus)}
        wrong = [f"REFUSED, {problem}" for problem in rows[name].get("refused_because", [])]
        shown = [s["text"] for s in rows[name].get("added", rows[name].get("sentences"))]
        print(name, *wrong, *shown, sep="\n  ")
    text = json.dumps(
        {"method": args.method, "commit": made_by, **settings, "cases": rows},
        indent=2,
        ensure_ascii=False,
    )
    # A test result is only ever created. This also holds if it appeared during the run.
    try:
        with out.open("x" if args.which == "test" else "w", encoding="utf-8") as file:
            file.write(text + "\n")
    except FileExistsError:
        print(f"{out.name} appeared during this run. It is kept, not replaced.", file=sys.stderr)
        return 1
    print(f"saved {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
