# Retrieval evaluation

The question: given a clue, which of GitHub's 26 change notes for version 2026-03-10 explains it?

`notes.json` is copied from [GitHub Docs](https://github.com/github/docs) (© GitHub, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)), split into one record for each note.

| File | What it is | Made by |
|---|---|---|
| `notes.json` | The 26 notes, parsed from the changelog the rules cite. Source url and digest included | `uv run python -m auditor.evidence.notes rules/github/2026-03-10-rate-limit-rate.json evaluation/retrieval/notes.json` |
| `split.json` | 13 *tune* notes and 13 *test* notes, stratified by note type and ordered by a seeded hash, before any search code exists | `uv run python evaluation/retrieval/split.py` |
| `questions.json` | One *exact* question per note, naming its field or route, and one *plain* question per note, describing the symptom without any names | Exact: drafted by Claude, reviewed by the owner. Plain: written by Claude at the owner's request, before any search code existed |
| `run.py` | Runs one search method on one half of the questions and saves every question's rank | `uv run python evaluation/retrieval/run.py bm25` (add `--set test` only once, at the end) |
| `results.json` | For each method and half: settings, the commit that produced it, Recall@3 and MRR, and every question's rank | `run.py` |
| `abstention_questions.json` | 52 questions no note explains (half tune, half held-out) and 26 new ones with an answer (all held-out) | Written by Claude and frozen before any score was seen |
| `abstain.py` | Chooses the score below which search should say "I don't know", then tests it once | `uv run python evaluation/retrieval/abstain.py bm25` |
| `abstention.json` | For each method and set: cutoff, mistakes, and every question's best score | `abstain.py` |

## Tune results

| Method | Exact: Recall@3 | Exact: MRR | Plain: Recall@3 | Plain: MRR | All: Recall@3 | All: MRR |
|---|---|---|---|---|---|---|
| B1 BM25, whole note (k1 1.5, b 0.75) | 13 of 13 | 0.949 | 11 of 13 | 0.727 | 24 of 26 | 0.838 |
| B2 BM25, title + 50-word chunks | 13 of 13 | 1.0 | 11 of 13 | 0.672 | 24 of 26 | 0.836 |
| B3 Embeddings, whole note | 13 of 13 | 1.0 | 13 of 13 | 0.962 | **26 of 26** | **0.981** |
| B4 Hybrid of B1 and B3 (k = 60) | 13 of 13 | 0.962 | 12 of 13 | 0.894 | 25 of 26 | 0.928 |

A step is kept only if it puts at least 2 more right notes in the top 3 on these questions and MRR does not drop.

- **Chunks: dropped.** No gain in the top 3.
- **Embeddings: kept.** Both keyword misses are fixed (note 1's plain question from rank 26 to 1, note 9's from 4 to 1), and no question left the top 3. One question ranks lower than before: note 22's plain one, from 1 to 2.
- **Hybrid: dropped.** It is worse than embeddings alone, because a very bad keyword rank pulls down a good embedding rank (note 1's plain question falls to 8).

The embedding runs used `embeddinggemma:latest` through Ollama 0.32.13 on the owner's Mac. The model digest is in `results.json`. The longest note (12) is 1,618 tokens, so none was cut at the model's 2,048 limit. CI has no Ollama: it recomputes the two keyword results from scratch, but for the other two it only checks that the summary matches the saved ranks. To repeat them:

    ollama pull embeddinggemma
    uv run python evaluation/retrieval/run.py embeddings
    uv run python evaluation/retrieval/run.py hybrid

## Final test results

The baseline and the chosen method ran once each on the 26 test questions, on 23 December. Nothing was changed afterwards. **Quote these numbers, not the tune ones.**

| Method | Exact: Recall@3 | Exact: MRR | Plain: Recall@3 | Plain: MRR | All: Recall@3 | All: MRR |
|---|---|---|---|---|---|---|
| B1 BM25, whole note | 13 of 13 | 1.0 | 8 of 13 | 0.661 | 21 of 26 | 0.830 |
| B3 Embeddings, whole note | 13 of 13 | 1.0 | 11 of 13 | 0.791 | **24 of 26** | **0.896** |

- Embeddings ranked the right note higher on 4 questions, the same on 22 and lower on none. The 4 are the plain questions for notes 7 (rank 4 to 3), 13 (2 to 1), 14 (4 to 1) and 16 (7 to 2).
- Both methods missed the plain questions for notes 18 (rank 5) and 21 (rank 4). Both notes are about removing the old hub feature, and the questions say "push subscription" instead.
- With exact names in the question, keyword search is already perfect. Embeddings help only with everyday wording.
- Embeddings scored lower than in practice (24 against 26). That is why the test half was held back.
- Four changed questions are too few to prove that embeddings are always better.

## Can search say "I don't know"? Not yet

Search always returns a note, even when none fits. A cutoff on the best score was chosen on the tune questions, then tested once on 52 new held-out questions. To pass, it had to refuse at least 20 of 26 questions with no answer and wrongly refuse at most 3 of 26 with one.

| Method | No answer: refused | Has an answer: wrongly refused | Right note in top 3, when it answered | Passed? |
|---|---|---|---|---|
| BM25 | 22 of 26 | 11 of 26 (2 exact, 9 plain) | 13 of 15 | No |
| Embeddings | 22 of 26 | 12 of 26 (1 exact, 11 plain) | 14 of 14 | No |

So no cutoff is switched on. The held-out set is used up: a new idea needs new questions.

Rules:
- Search methods are tuned on the tune notes' questions only. The test questions are run once, at the end.
- All 52 questions are written, and `questions.json` is frozen (23 December). A test pins its digest, so any edit fails CI.
- `tests/test_retrieval_questions.py` rejects a plain question that contains a backtick, a slash or a code name from its note (see `hints.py`), and an exact question that quotes a name its note does not contain.
