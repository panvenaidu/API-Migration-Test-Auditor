"""Score the frozen detector and the plain-search baseline once, on the held-out projects.

    UV_PROJECT_ENVIRONMENT=/somewhere/venv-3.14 uv run --python 3.14.4 \\
        python -I evaluation/score_detection.py \\
        --labels /path/outside/the/repo/labels.json --cache /some/empty/folder

A separate environment keeps the usual 3.12 one in .venv as it is. -I keeps Python from
loading code from the current folder.

The labels file is private and stays outside this repository: it names the projects, and some
of them are possible live bugs. This script refuses a labels file or a private output inside
the repository. Only aggregate counts are written here, to evaluation/results/detection.md.

Before scoring, it checks that it is the frozen run:
- the Python version is the one the labels name;
- src/auditor/discover/detector.py has the frozen sha256;
- the imported detector is this repository's file;
- the detector and the rules have not changed since the frozen commit, and hold no untracked
  file;
- the labels, the private output and the cache are outside the repository, and the cache is
  empty;
- evaluation/results/detection.md does not exist yet, so the scoring happens once.

Then, for each project, it downloads the pinned archive, checks its sha256 before opening it,
unpacks it with the safe "data" filter and reads it. Nothing in a project is run.

The unit is one project per rule. Only merge_commit_sha has real cases. Precision is counted
over confirmed and harmless projects; leads are reported apart and are never counted as
correct. Every alert for the rate rule is false.
"""

import argparse
import hashlib
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from auditor.discover import detector
from auditor.replay.case import Source, fetch

ROOT = Path(__file__).resolve().parents[1]
DETECTOR = ROOT / "src" / "auditor" / "discover" / "detector.py"
PUBLIC = ROOT / "evaluation" / "results" / "detection.md"
MERGE_FIELD, RATE_FIELD = "merge_commit_sha", "rate"
METHODS = ("baseline", "detector")


def inside_repository(path: Path) -> bool:
    return path.resolve().is_relative_to(ROOT)


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


LABELS = frozenset({"confirmed", "lead", "harmless"})
WATCHED = ("src/auditor/discover", "rules")


def unchanged_since(commit: str) -> bool:
    """True when the detector and the rules match the frozen commit exactly: no edits, and no
    untracked file that load_rules or an import could pick up. A missing commit (a shallow
    clone) counts as changed, so the run is refused rather than unproven."""
    diff = subprocess.run(["git", "diff", "--quiet", commit, "--", *WATCHED], cwd=ROOT, check=False)
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--", *WATCHED],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return diff.returncode == 0 and status.returncode == 0 and not status.stdout.strip()


def preflight(labels: dict, labels_path: Path, private_out: Path, cache: Path) -> list[str]:
    """Every reason this run is not the frozen, once-only run. Empty means go."""
    frozen = labels["scored_with"]
    problems = []
    if any(inside_repository(p) for p in (labels_path, private_out, cache)):
        problems.append(
            "the labels, the private output and the cache must stay outside the repository"
        )
    if cache.exists() and (not cache.is_dir() or any(cache.iterdir())):
        problems.append(f"{cache} must be an empty folder")
    if platform.python_version() != frozen["python"]:
        problems.append(f"Python is {platform.python_version()}, not {frozen['python']}")
    if Path(detector.__file__).resolve() != DETECTOR:
        problems.append(f"the imported detector is {detector.__file__}, not this repository's")
    if file_sha256(DETECTOR) != frozen["detector_py_sha256"]:
        problems.append("detector.py is not the frozen file")
    if not unchanged_since(frozen["detector_commit"]):
        problems.append("the detector or the rules changed since the frozen commit")
    if PUBLIC.exists():
        problems.append(f"{PUBLIC.name} exists: the scoring has already run once")
    projects = labels.get("projects", [])
    if unknown := sorted({p.get("label") for p in projects} - LABELS, key=str):
        problems.append(f"unknown labels: {unknown}")
    if any(not p.get("archive_sha256") for p in projects):
        problems.append("every project needs an archive_sha256")
    return problems


def rule_ids(rules: list) -> dict[str, str]:
    """Field name -> rule id, for the two rules."""
    result = {}
    for rule in rules:
        for match in rule.matches:
            result[detector.field_name(match.field_path)] = rule.id
    return result


def observe(folder: Path, project: dict, rules: list) -> dict:
    """What both methods say about one unpacked project."""
    read = detector.read_project(folder)
    candidates = detector.detect(read, rules, project["repository"], project["commit"])
    hits = detector.baseline(read, rules)
    ids = rule_ids(rules)
    result = {"files_skipped": len(read.skipped)}
    for name in (MERGE_FIELD, RATE_FIELD):
        mocks = {c.locations[0].path for c in candidates if c.rule_id == ids[name]}
        found = {hit.path for hit in hits[ids[name]]}
        result[name] = {
            "detector": bool(mocks),
            "baseline": bool(found),
            "detector_right_file": project["fake_file"] in mocks,
            "baseline_right_file": project["fake_file"] in found,
        }
    return result


def score(rows: list[dict]) -> dict:
    """Aggregate counts for each method. rows: label plus what observe() returned."""
    judged = [r for r in rows if r["label"] in ("confirmed", "harmless")]
    confirmed = [r for r in rows if r["label"] == "confirmed"]
    leads = [r for r in rows if r["label"] == "lead"]
    result = {}
    for method in METHODS:
        alerts = [r for r in judged if r[MERGE_FIELD][method]]
        pointed = [r for r in confirmed + leads if r[MERGE_FIELD][method]]
        result[method] = {
            "alerts": len(alerts),
            "correct_alerts": sum(r["label"] == "confirmed" for r in alerts),
            "confirmed_found": sum(r[MERGE_FIELD][method] for r in confirmed),
            "confirmed": len(confirmed),
            "leads_flagged": sum(r[MERGE_FIELD][method] for r in leads),
            "leads": len(leads),
            "right_fake_file": sum(r[MERGE_FIELD][f"{method}_right_file"] for r in pointed),
            "alerts_on_confirmed_and_leads": len(pointed),
            "rate_false_alerts": sum(r[RATE_FIELD][method] for r in rows),
            "projects": len(rows),
        }
    return result


def markdown(counts: dict, rows: list[dict], context: dict) -> str:
    b, d = counts["baseline"], counts["detector"]

    def row(name: str, key: str, of: str | None = None) -> str:
        cell = (lambda m: f"{m[key]} of {m[of]}") if of else (lambda m: str(m[key]))
        return f"| {name} | {cell(b)} | {cell(d)} |"

    harmless = sum(r["label"] == "harmless" for r in rows)
    skipped = sum(r["files_skipped"] for r in rows)
    lines = [
        "# Detection results (week 3)",
        "",
        "Scored once, on held-out projects neither method had seen. Raw counts. The unit is one",
        "project per rule. Project names stay private, because some may be live bugs.",
        "",
        f"- Detector commit: `{context['detector_commit']}`. Python {context['python']}.",
        f"- Scored at commit `{context['commit']}` on {context['date']}.",
        f"- Projects: {b['confirmed']} confirmed, {b['leads']} leads, {harmless} harmless.",
        f"- Files that could not be read, across all projects: {skipped}.",
        "",
        "| Measure (`merge_commit_sha` rule) | Plain search | Detector |",
        "|---|---|---|",
        row("Alerts, on confirmed and harmless projects", "alerts"),
        row("Precision: correct alerts", "correct_alerts", "alerts"),
        row("Recall: confirmed cases found", "confirmed_found", "confirmed"),
        row("Leads flagged (reported apart, never counted as correct)", "leads_flagged", "leads"),
        row(
            "Alerts on confirmed cases and leads that point at the labelled fake file",
            "right_fake_file",
            "alerts_on_confirmed_and_leads",
        ),
        "",
        "| Measure (`rate` rule, which has no real case) | Plain search | Detector |",
        "|---|---|---|",
        row("False alerts, across all projects", "rate_false_alerts", "projects"),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True, help="an empty folder for archives")
    parser.add_argument("--private-out", type=Path, help="per-project table; default: by labels")
    args = parser.parse_args(argv)
    labels = json.loads(args.labels.read_text(encoding="utf-8"))
    private_out = args.private_out or args.labels.with_name("detection-private.json")
    if problems := preflight(labels, args.labels, private_out, args.cache):
        for problem in problems:
            print(f"refused: {problem}", file=sys.stderr)
        return 2
    args.cache.mkdir(parents=True, exist_ok=True)
    rules = detector.load_rules(ROOT / "rules" / "github")
    rows = []
    for number, project in enumerate(labels["projects"], start=1):
        name = f"p{number:02d}"
        root = args.cache / name
        root.mkdir()
        source = Source(url=project["archive_url"], sha256=project["archive_sha256"])
        folder = fetch(name, source, root)
        rows.append({"label": project["label"], **observe(folder, project, rules)})
        print(f"{name}: read", file=sys.stderr)
    counts = score(rows)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()
    context = {
        "detector_commit": labels["scored_with"]["detector_commit"],
        "python": platform.python_version(),
        "commit": commit,
        "date": datetime.now(UTC).date().isoformat(),
    }
    private = [
        {"repository": p["repository"], "commit": p["commit"], **row}
        for p, row in zip(labels["projects"], rows, strict=True)
    ]
    private_out.write_text(
        json.dumps({"context": context, "counts": counts, "projects": private}, indent=2) + "\n",
        encoding="utf-8",
    )
    PUBLIC.parent.mkdir(parents=True, exist_ok=True)
    PUBLIC.write_text(markdown(counts, rows, context), encoding="utf-8")
    print(PUBLIC.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
