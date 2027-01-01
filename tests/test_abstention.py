"""Checks on "I don't know": the cutoff in search.py and how it was chosen and tested."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from auditor.evidence.search import CUTOFFS, answer

FOLDER = Path(__file__).parents[1] / "evaluation" / "retrieval"
sys.path.insert(0, str(FOLDER))
import abstain
import hints

DATA = json.loads((FOLDER / "abstention_questions.json").read_text())
NOTES = {n["number"]: n for n in json.loads((FOLDER / "notes.json").read_text())["notes"]}
FROZEN = json.loads((FOLDER / "questions.json").read_text())["questions"]
SPLIT = json.loads((FOLDER / "split.json").read_text())
RESULTS_FILE = FOLDER / "abstention.json"
RUNS = json.loads(RESULTS_FILE.read_text())["runs"] if RESULTS_FILE.exists() else []


def test_a_strong_match_is_answered_best_first():
    assert answer({1: 0.2, 2: 0.9, 3: 0.5, 4: 0.6}, cutoff=0.8) == [2, 4, 3]


def test_a_weak_match_is_not_answered():
    assert answer({1: 0.2, 2: 0.79}, cutoff=0.8) == []


def test_a_score_at_the_cutoff_is_answered():
    assert answer({1: 0.2, 2: 0.8}, cutoff=0.8, top=1) == [2]


def test_no_notes_means_no_answer():
    assert answer({}, cutoff=0.8) == []


def rows(answerable, unanswerable):
    return [{"note": 1, "best_score": s} for s in answerable] + [
        {"note": None, "best_score": s} for s in unanswerable
    ]


def test_a_clean_gap_puts_the_cutoff_in_its_middle():
    assert abstain.choose_cutoff(rows([0.8, 0.9], [0.1, 0.4])) == pytest.approx(0.6)


def test_a_tie_prefers_silence():
    # 0.3 lets one wrong answer through, 0.7 loses one right one. Both make one mistake.
    chosen = rows([0.4, 0.8, 0.9], [0.1, 0.2, 0.6])
    assert abstain.mistakes(chosen, 0.3) == (1, 0)
    assert abstain.mistakes(chosen, 0.7) == (0, 1)
    assert abstain.choose_cutoff(chosen) == pytest.approx(0.7)


def test_the_pass_mark():
    good = rows([0.9] * 23 + [0.1] * 3, [0.1] * 20 + [0.9] * 6)
    assert abstain.passes(good, 0.5)
    assert not abstain.passes(rows([0.9] * 22 + [0.1] * 4, [0.1] * 26), 0.5)
    assert not abstain.passes(rows([0.9] * 26, [0.1] * 19 + [0.9] * 7), 0.5)


def test_new_questions_have_the_expected_shape():
    everything = DATA["unanswerable"] + DATA["answerable"] + FROZEN
    assert len({q["id"] for q in everything}) == len({q["text"].lower() for q in everything}) == 130
    assert [q["note"] for q in DATA["answerable"]] == list(NOTES)
    assert {q["set"] for q in DATA["answerable"]} == {"held-out"}


def test_unanswerable_questions_are_halved_by_a_seeded_hash():
    def order(q):
        return hashlib.sha256(f"{DATA['seed']}:{q['id']}".encode()).hexdigest()

    for group in {q["group"] for q in DATA["unanswerable"]}:
        members = sorted((q for q in DATA["unanswerable"] if q["group"] == group), key=order)
        half = len(members) // 2
        assert [q["set"] for q in members] == ["tune"] * half + ["held-out"] * half


@pytest.mark.parametrize("q", DATA["answerable"], ids=lambda q: q["id"])
def test_new_plain_questions_give_no_name_away(q):
    if q["kind"] == "plain":
        assert hints.leaks(q["text"], NOTES[q["note"]]) == []


def test_neither_set_loads_an_old_test_question():
    old_test = {q["id"] for q in FROZEN if q["note"] in SPLIT["test"]}
    sets = {which: {q["id"] for q in abstain.questions(which)} for which in ("tune", "held-out")}
    assert len(sets["tune"]) == len(sets["held-out"]) == 52
    assert not (sets["tune"] | sets["held-out"]) & old_test
    assert not sets["tune"] & sets["held-out"]


# Frozen before any score was seen. Any later edit fails CI.
QUESTIONS_SHA256 = "b36dd225490a7fc2cf04d4423638284a65f301d0cc0b100680dcb82359247153"


def test_the_new_questions_are_frozen():
    digest = hashlib.sha256((FOLDER / "abstention_questions.json").read_bytes()).hexdigest()
    assert digest == QUESTIONS_SHA256


def test_the_held_out_set_runs_only_once(monkeypatch):
    def never(*args):
        raise AssertionError("the held-out questions were run")

    monkeypatch.setattr(abstain, "score", never)
    clean = {"sha": "abc", "uncommitted_changes": False}
    monkeypatch.setattr(abstain.run, "commit", lambda: clean)
    monkeypatch.setitem(abstain.CUTOFFS, "bm25", 1.0)
    with pytest.raises(SystemExit, match="runs once"):
        abstain.record("bm25", "held-out", {"runs": [{"method": "bm25", "set": "held-out"}]})
    monkeypatch.setattr(abstain.run, "commit", lambda: {**clean, "uncommitted_changes": True})
    with pytest.raises(SystemExit, match="Commit every change"):
        abstain.record("bm25", "held-out", {"runs": []})
    monkeypatch.delitem(abstain.CUTOFFS, "bm25")
    with pytest.raises(SystemExit, match="Choose the cutoff"):
        abstain.record("bm25", "held-out", {"runs": []})


@pytest.mark.parametrize("entry", RUNS, ids=lambda e: f"{e['method']}-{e['set']}")
def test_saved_results_can_be_recomputed(entry):
    saved = entry["questions"]
    assert [r["id"] for r in saved] == [q["id"] for q in abstain.questions(entry["set"])]
    if "model" not in entry["settings"]:
        assert abstain.score(entry["method"], entry["set"]) == saved
    if entry["set"] == "tune":
        assert abstain.choose_cutoff(saved) == entry["cutoff"]
    else:
        assert abstain.passes(saved, entry["cutoff"]) == entry["passed"]
    assert abstain.summary(saved, entry["cutoff"]) == entry["summary"]
    # The product uses exactly the cutoff that the tune set chose.
    assert entry["cutoff"] == CUTOFFS[entry["method"]]
