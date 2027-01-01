# Evaluation

Split definitions and scoring live here, apart from detection.

- Plotroom #483 is a development example. Never count it in accuracy results.
- Do not commit answers for held-out cases to this repository. Detection must not see them.
- Put forks and repeats of the same incident in the same split.
- The saved measurements are unchanged. The notes for each test explain the sample and limitations.

## Detection scoring

`score_detection.py` scores the frozen detector and the plain-search baseline once, on the held-out projects. The labels file it reads stays outside this repository, and the script refuses one inside it. It also refuses to run on any Python other than the one the labels name, on a changed detector or rules, or a second time. Only aggregate counts are committed, in `results/detection.md`. The per-project table stays private.

`sorting.py` measures the sorter (`src/auditor/discover/sorter.py`) on the practice cases of the second test: how many cases a person reads before every real bug is found. It prints counts only, and refuses any labels file but the frozen practice file. The results are in `results/sorting-practice.md`. It is not the final test.

`score_sorting.py` is the final test of the sorter. It accepts only the final labels file, by its sha256. **It ran once, on 25 December 2026, and must not run again.** The sorter was not shown to be better: it beat plain search but not the old detector. The counts are in [`results/detection-2.md`](results/detection-2.md). The 30 cases are used up: nobody tunes on them.

`has_alert.py` found the cases for the [third test](../docs/detection-test-3.md). It says only if the detector alerts on a project, so the session that labels never learns which group an alarm is in.

`score_alarms.py` is the third test. It accepts only the final labels, by their sha256. **It ran once, on 28 December 2026, and must not run again.** The result is "too small to tell": 3 confirmed cases, and 5 were needed. The counts are in [`results/detection-3.md`](results/detection-3.md), the notes in [`results/detection-3-notes.md`](results/detection-3-notes.md). The 30 cases are used up: nobody tunes on them. It uses the one-time lock of `score_sorting.py`, with its own file, and downloads with `src/auditor/archives.py`, under the size limit of the collection.
