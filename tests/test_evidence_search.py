"""Checks on keyword search (src/auditor/evidence/search.py) and its runner."""

import importlib.util
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from auditor.evidence.search import (
    BM25,
    ChunkedBM25,
    Embeddings,
    Hybrid,
    chunks,
    cosine,
    fuse,
    rank_of,
    tokens,
)

FOLDER = Path(__file__).parents[1] / "evaluation" / "retrieval"
spec = importlib.util.spec_from_file_location("run", FOLDER / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


def test_tokens_lowercase_and_split_underscored_names():
    assert tokens("No `merge_commit_sha` in GET /repos/{owner}") == [
        "no",
        "merge_commit_sha",
        "merge",
        "commit",
        "sha",
        "in",
        "get",
        "repos",
        "owner",
    ]


def test_a_rare_word_outranks_a_common_one():
    search = BM25({1: "apple banana", 2: "banana cherry", 3: "banana date"})
    scores = search.scores("apple banana")
    assert max(scores, key=scores.get) == 1


def test_a_long_note_is_penalised_for_its_length():
    search = BM25({1: "token", 2: "token " + "filler " * 50, 3: "other"})
    scores = search.scores("token")
    assert scores[1] > scores[2] > scores[3] == 0


def test_chunks_overlap_cover_every_word_and_repeat_the_title():
    words = [f"w{i}" for i in range(120)]
    pieces = chunks({"title": "T", "body": " ".join(words), "endpoints": []}, 50, 25)
    assert [p.split()[1] for p in pieces] == ["w0", "w25", "w50", "w75"]
    assert all(p.startswith("T ") for p in pieces)
    assert {w for p in pieces for w in p.split()[1:]} == set(words)
    assert chunks({"title": "T", "body": "", "endpoints": []}) == ["T"]


def test_a_note_scores_as_its_best_chunk():
    notes = [
        {"number": 1, "title": "one", "body": "filler " * 200 + "token", "endpoints": []},
        {"number": 2, "title": "two", "body": "other", "endpoints": []},
    ]
    scores = ChunkedBM25(notes, 50, 25, 1.5, 0.75).scores("token")
    assert scores[1] > scores[2] == 0


def fake_embed(texts):
    """Counts two ideas, so different words for one idea land close together."""
    ideas = (("quota", "limit"), ("team", "group"))
    return [[0.1 + sum(t.lower().count(w) for w in idea) for idea in ideas] for t in texts]


NOTES = [
    {"number": 1, "title": "Rate limit", "body": "", "endpoints": []},
    {"number": 2, "title": "New team", "body": "", "endpoints": []},
]


def test_embeddings_can_match_without_a_shared_word():
    question = "my quota is gone"
    assert BM25({1: "Rate limit", 2: "New team"}).scores(question) == {1: 0, 2: 0}
    assert rank_of(Embeddings(NOTES, fake_embed).scores(question), 1) == 1


def test_fusion_rewards_a_note_both_rankings_like():
    fused = fuse([{1: 9.0, 2: 8.0, 3: 1.0}, {1: 0.1, 2: 0.9, 3: 0.8}])
    assert max(fused, key=fused.get) == 2
    assert fused[2] == pytest.approx(1 / 62 + 1 / 61)


def test_cosine_of_an_all_zero_vector_is_zero():
    assert cosine([0.0, 0.0], [1.0, 2.0]) == 0.0
    assert cosine([1.0, 2.0], [2.0, 4.0]) == pytest.approx(1.0)


class Fixed:
    def __init__(self, scores):
        self.fixed = scores

    def scores(self, query):
        return self.fixed


def test_hybrid_orders_notes_by_both_rankings():
    # Ranks: first gives 1, 2, 3, 4 and second gives 4, 1, 2, 3.
    first, second = Fixed({1: 9, 2: 8, 3: 7, 4: 6}), Fixed({1: 0.1, 2: 0.9, 3: 0.8, 4: 0.7})
    scores = Hybrid(first, second).scores("any")
    assert sorted(scores, key=scores.get, reverse=True) == [2, 1, 3, 4]


def test_model_used_reports_the_installed_model(monkeypatch):
    answers = {
        "tags": {"models": [{"name": "other", "digest": "x"}, {"name": run.MODEL, "digest": "d"}]},
        "version": {"version": "1.2.3"},
    }
    monkeypatch.setattr(run, "ollama", answers.get)
    assert run.model_used() == {"digest": "d", "ollama_version": "1.2.3"}
    answers["tags"] = {"models": []}
    with pytest.raises(SystemExit, match="ollama pull"):
        run.model_used()


def clean(value):
    return lambda: {"sha": "abc", "uncommitted_changes": not value}


def test_a_second_tune_run_replaces_the_first_and_keeps_the_rest(monkeypatch):
    monkeypatch.setattr(run, "commit", clean(False))
    other = {"method": "hybrid", "set": "tune"}
    results = {"runs": [{"method": "bm25", "set": "tune", "summary": "old"}, other]}
    entry = run.record("bm25", "tune", results)
    assert results["runs"] == [other, entry]
    assert entry["summary"]["all"]["of"] == 26


def test_the_test_half_needs_a_clean_repository(monkeypatch):
    def never(*args):
        raise AssertionError("the test questions were run")

    monkeypatch.setattr(run, "ranks", never)
    monkeypatch.setattr(run, "commit", clean(False))
    results = {"runs": []}
    with pytest.raises(SystemExit, match="Commit every change"):
        run.record("bm25", "test", results)
    assert results == {"runs": []}


@pytest.mark.parametrize("method", run.METHODS)
def test_every_method_ranks_all_tune_questions(method):
    rows = run.ranks(method, "tune", fake_embed)
    assert len(rows) == 26 and all(1 <= r["rank"] <= 26 for r in rows)


def test_ties_count_against_the_right_note():
    assert rank_of({1: 0.0, 2: 0.0, 3: 0.0}, 1) == 3
    assert rank_of({1: 2.0, 2: 1.0, 3: 2.0}, 3) == 2
    assert rank_of({1: 2.0, 2: 1.0, 3: 0.5}, 1) == 1


def test_summary_counts_recall_at_3_and_mrr():
    rows = [
        {"kind": "exact", "rank": 1},
        {"kind": "exact", "rank": 4},
        {"kind": "plain", "rank": 2},
    ]
    assert run.summary(rows) == {
        "exact": {"recall_at_3": 1, "of": 2, "mrr": 0.625},
        "plain": {"recall_at_3": 1, "of": 1, "mrr": 0.5},
        "all": {"recall_at_3": 2, "of": 3, "mrr": 0.583},
    }


# CI has no Ollama, so results that used a model cannot be recomputed there.
RESULTS = json.loads((FOLDER / "results.json").read_text())["runs"]


@pytest.mark.parametrize("entry", RESULTS, ids=lambda e: f"{e['method']}-{e['set']}")
def test_saved_results_can_be_recomputed(entry):
    if "model" in entry["settings"]:
        assert run.summary(entry["questions"]) == entry["summary"]
        assert entry["settings"]["digest"] and entry["settings"]["ollama_version"]
        return
    rows = run.ranks(entry["method"], entry["set"])
    assert [{k: r[k] for k in ("id", "note", "kind", "rank")} for r in rows] == entry["questions"]
    assert run.summary(rows) == entry["summary"]


@pytest.mark.parametrize("entry", RESULTS, ids=lambda e: f"{e['method']}-{e['set']}")
def test_each_run_uses_exactly_the_questions_of_its_half(entry):
    half = set(json.loads((FOLDER / "split.json").read_text())[entry["set"]])
    asked = [(q["note"], q["kind"]) for q in entry["questions"]]
    assert len(asked) == 26
    assert set(asked) == {(note, kind) for note in half for kind in ("exact", "plain")}


def test_the_test_half_runs_only_once():
    results = {"runs": [{"method": "bm25", "set": "test"}]}
    with pytest.raises(SystemExit, match="once"):
        run.record("bm25", "test", results)


def test_no_proxy_ever_gets_what_the_local_model_is_asked():
    """The app's code goes to the model. A subprocess, so the setting is read as a user's is."""
    asked = []

    class Proxy(BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{server.server_port}"
    env = {key: value for key, value in os.environ.items() if key.lower() != "no_proxy"}
    script = (
        "import contextlib\n"
        "from auditor.evidence.search import ollama\n"
        # Ollama may be missing, or not have the model. Only the proxy matters.
        "with contextlib.suppress(OSError, ValueError):\n"
        "    ollama('chat', {'model': 'none', 'messages': []})\n"
    )
    try:
        env |= {"http_proxy": address, "HTTP_PROXY": address}
        subprocess.run([sys.executable, "-c", script], env=env, check=True, timeout=60)
    finally:
        server.shutdown()
        server.server_close()
    assert asked == []
