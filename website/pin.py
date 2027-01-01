"""Record which result each saved explanation belongs to, in explained.json.

    uv run python website/pin.py

This is the only step that needs a network. For each saved explanation it reads the project's code
lines from GitHub at the pinned commit, builds the evidence again and compares its digest with the
saved one. It writes nothing unless every digest is the same. It asks no AI model, scores nothing
and does not change the saved explanations. The website is then built from explained.json, offline.
"""

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]
FOLDER = ROOT / "evaluation/explanations"
OUT = Path(__file__).with_name("explained.json")


def runner():
    """The script that made the explanations. It knows the case behind each name."""
    spec = importlib.util.spec_from_file_location("explanations_run", FOLDER / "run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    run = runner()
    corpus = run.saved_notes()
    pinned = {}
    for which, names in run.SETS.items():
        saved = json.loads((FOLDER / f"{which}-template.json").read_text("utf-8"))["cases"]
        cases = run.cases(which)
        for name in names:
            case = cases[name]
            digest = run.explain("template", case, corpus)["evidence_sha256"]
            if digest != saved[name]["evidence_sha256"]:
                print(f"{name}: the evidence is not what was explained", file=sys.stderr)
                return 1
            pinned[name] = {
                "finding_id": case.finding.id,
                "repository": case.candidate.repository,
                "commit": case.candidate.commit,
                "evidence_sha256": digest,
            }
    OUT.write_text(json.dumps(pinned, indent=2) + "\n", encoding="utf-8")
    print(f"{OUT}: {len(pinned)} explanations, all digests the same")
    return 0


if __name__ == "__main__":
    sys.exit(main())
