# AI and search

The auditor is not a chatbot. Most of it is fixed rules.

| Part | State |
|---|---|
| Exact lookup of the evidence for a finding | Always on |
| Fixed explanation sentences | Always on |
| Local AI sentence on what the app does with the field | Only with `--explain-with-ai` |
| Search of change notes by words or meaning | Experiment only |
| "No note fits" cutoff for search | Failed its test, off |

## Evidence lookup

A bare "failed" does not help a developer. For each finding the report looks up GitHub's change note, the app lines that ask for the version and read the field, the fake response, the test and the run results.

The finding already knows its rule, and the rule names the field and endpoints, so exactly one note fits. If none or several fit, there is no explanation. Search could only add mistakes here. The evidence is retrieved, then fixed sentences (and optionally a model) write from it, with each sentence citing its source.

## Searching the change notes

Search matters when there is only a description, such as "my rate limit check broke". GitHub's 26 breaking changes for version 2026-03-10 are stored as records in [`notes.json`](../evaluation/retrieval/notes.json).

- **By words (BM25):** scores shared words, weighting rare ones higher. Plain Python.
- **By meaning:** [EmbeddingGemma](https://ollama.com/library/embeddinggemma), a free 622 MB local model, turns texts into vectors and ranks by similarity.

Method:

1. 52 questions, two per note: one naming the field, one in everyday words. An AI assistant wrote or drafted them.
2. Half the notes were for practice and half held out, fixed before any search code.
3. A change was kept only if it added at least 2 right notes to the top 3 in practice.
4. The final methods ran once on the held-out half.

| Method | Practice top 3 | Practice MRR | Final top 3 | Final MRR |
|---|---|---|---|---|
| By words | 24 of 26 | 0.838 | 21 of 26 | 0.830 |
| By words, notes in chunks | 24 of 26 | 0.836 | dropped | |
| By meaning | 26 of 26 | 0.981 | **24 of 26** | **0.896** |
| Both combined | 25 of 26 | 0.928 | dropped | |

Meaning helps with everyday wording (11 of 13 against 8 of 13). With the field named, both find 13 of 13. Only one embedding model was tried.

A cutoff for "no note fits" wrongly refused 12 of 26 good questions (11 by words), where 3 were allowed, so search always answers, even when nothing is relevant. That is one reason it is not in the product. With 26 notes, no vector database is needed.

Numbers and scripts: [`evaluation/retrieval/`](../evaluation/retrieval/README.md).

## The optional AI sentence

Fixed sentences say what changed, what the runs showed and what to do next. They cannot say what the app uses the value for. A local model fills that one gap.

- **Input:** the field name and the function around the line that reads it. It is not told the verdict, and code stays on your computer.
- **Model:** `qwen3.5:9b` through [Ollama](https://ollama.com). No other model was compared at test time, so it is a working choice. About 6 GB of memory.
- **Check:** a sentence is rejected if it cites missing evidence, uses a name or number not in it, guesses, overclaims or is cut off. If one fails, all AI sentences are dropped. The check cannot catch a false sentence made of real names, so AI sentences are marked and link to the code.
- **Measured:** 10 of 10 sentences supported on 5 cases; not blind ([details](../evaluation/explanations/README.md)).

## Why AI cannot decide

The verdict follows from nine runs by fixed rules, and is written before any model is asked. The AI code receives one function and returns sentences; it has no way to change a finding. In practice runs the model once stated something the replay had not shown, which is why it is kept out of the verdict.
