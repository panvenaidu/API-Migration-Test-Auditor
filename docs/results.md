# Results

These results come from small samples. The tables distinguish replay outcomes from detection and search accuracy.

## Read these first

- **All confirmed bugs are about one field,** `merge_commit_sha`.
- **Cases picked by hand show that the tool can work, not how accurate it is.**
- **The number of software tests says nothing about finding bugs.**
- "Confirmed" in the detection tests means confirmed by **reading** code. Nothing ran.
- Project names from the held-out tests are withheld.

| Kind of case | Used for |
|---|---|
| Development: 4 known bugs and 2 fixed versions | Building the tool |
| Real projects not used before, picked by hand | Checking it works on other code |
| Practice | Choosing settings, never the final number |
| Held out, used once | The only numbers that measure how well a part works |
| Made up (`tests/`) | Checking the code does what it should |

## Replay

Each step ran three times. The expected answers were written down before the runs.

| Case | Kind | Expected | Actual |
|---|---|---|---|
| Plotroom, before its fix | Broken | Failure shown | Failure shown |
| croft, before its fix | Broken | Failure shown | Failure shown |
| bolens/.github, before its fix | Broken | Failure shown | Failure shown |
| ARSI, before its fix | Broken | Failure shown | Failure shown |
| croft, after its fix | Fixed | Nothing to replay | Nothing to replay |
| Plotroom, after its fix, known test | Fixed | Inconclusive | Inconclusive |
| Plotroom, after its fix, second test | Fixed | No problem seen | **Inconclusive** |
| Plotroom, before its fix, second test | Test does not need the field | No problem seen | No problem seen |
| java-dependency-analyzer | Unaffected | No problem seen | No problem seen |
| OGAYN | Unaffected | No problem seen | No problem seen |

**9 of 10 as expected.** An AI assistant drafted most of the expected answers from the code, and the author approved them. The two Plotroom "second test" rows needed three tries, because the container and then the tool had a gap; the expectations were not changed. "Unaffected" is about one test in each project, not the whole project.

The four known bugs, reproduced and not discovered: each was already fixed by its maintainer.

| Case | Fix | What the missing field broke |
|---|---|---|
| [plotroom](../cases/plotroom-483/linux.json) | [mgd43b/plotroom #483](https://github.com/mgd43b/plotroom/pull/483) | A finished merge got no review |
| [croft](../cases/croft-release-label/linux.json) | [vitali87/croft 93f157a](https://github.com/vitali87/croft/commit/93f157ab3e1f34cb969ba6cd2976c9e98405069c) | A maintainer's "release now" label was ignored in the test |
| [bolens/.github](../cases/bolens-codeql-publish/linux.json) | [bolens/.github #76](https://github.com/bolens/.github/pull/76) | Security scan results were not published |
| [ARSI](../cases/arsi-native-merge/linux.json) | [ARSI-LAB/ARSI #79](https://github.com/ARSI-LAB/ARSI/pull/79) | A merge was not recognised |

### No clean pass on a fixed version yet

| Fixed version | Answer | Why |
|---|---|---|
| croft | Nothing to replay | The fix removed the field from the app and from the fake |
| Plotroom, known test | Inconclusive | The fixed app gets the value with a second request that the old fake refuses |
| Plotroom, second test | Inconclusive | Passed in all 9 runs, but the field was found 118 times in control runs and 122 times without it, so the comparison is not fair |

None of these shows that a fix is wrong, and none shows that it is right.

### Repeatability

A workflow reruns the saved replays on GitHub and compares the records: answer, outcome of each run, field counts, reason and input digests. Run times, explanation wording and the digests of the tool's own helper files may differ. On 1 January 2027, version 0.1.0 repeated 11 replays. The outcomes in all **110 saved records** (99 runs and 11 findings) matched. The [comparison](../evaluation/same_results.py) reported changed explanation wording for 8 findings and a different helper digest in 30 records. Run times are excluded. Repeating a result does not establish that it is correct.

## Detection

Detection is a first filter, not a verdict. Three tests, each run once. Each test asked a different question and chose its cases in a different way, so these numbers are not comparable accuracy scores. "Confirmed" means confirmed by reading the code; nothing ran.

### Test 1: which projects? (22 held-out projects: 8 confirmed, 9 harmless, 5 unsettled)

Measures whether the detector finds affected projects, compared with plain text search.


| | Plain search | Detector |
|---|---|---|
| Alerts on settled projects that were right | 8 of 13 | 6 of 9 |
| Confirmed cases found | 8 of 8 | 6 of 8 |
| False alerts for the common word `rate` | 14 of 22 | 0 of 22 |

The 5 unsettled projects are left out of the first two rows; the detector alerted on 4 of them. The projects had been found by searching for the field name, so plain search could not miss. On this field the detector is **not shown to be better than plain search**. No real `rate` case exists, so that row is about false alerts only. [Counts](../evaluation/results/detection.md)

### Test 2: which order? (30 cases: 5 confirmed, 25 harmless)

Measures whether a new ordering of alerts beats the detector, on cases where the word appears in both tests and app. That filter had already removed the easy cases.

Cases a person reads before every confirmed bug is found. Lower is better.

| Plain search | Existing detector | New ordering |
|---|---|---|
| 25.8 | **15.8** | 17.5 |

The new ordering won in practice and lost here, so the tool keeps the existing detector. That detector raised 18 alerts, of which 5 were right, and found all 5 confirmed cases. Half the cases were about the common word `assignee`, where none was confirmed. **Not fully blind:** an AI reviewer saw the labels before this test, against the protocol. [Protocol](detection-test-2.md) · [counts](../evaluation/results/detection-2.md)

### Test 3: less likely alerts (30 cases: 3 confirmed, 27 harmless)

Measures whether doubtful alerts can safely be moved to the end. Every case already had an alert.

| | Moved to "less likely" | Needed to pass |
|---|---|---|
| Confirmed cases | 0 of 3 | none, out of at least 5 |
| Harmless cases | 8 of 27 | at least 9 of 27 |

**Too small to tell.** Too few confirmed cases, and harmless cases also missed the mark by one. The group stays, marked unproven. **Not fully blind:** another AI saw label material before this test, and one label and one rule for projects that had disappeared changed after the freeze, before the run. Only projects where the detector alerts were included, so it says nothing about missed bugs. [Protocol](detection-test-3.md) · [counts](../evaluation/results/detection-3.md) · [notes](../evaluation/results/detection-3-notes.md)

## Search for the change note

26 held-out questions about 13 change notes, written by an AI assistant, run once per method.

| | Right note in top 3 | MRR |
|---|---|---|
| By words (BM25) | 21 of 26 | 0.830 |
| By meaning (EmbeddingGemma) | **24 of 26** | **0.896** |

The gain is on questions in everyday words. When the question names the field, both find 13 of 13. A "no note fits" cutoff **failed** for both. The product does not use this search. [Method](ai.md#searching-the-change-notes)

## AI explanations

One run on 5 cases, with the pass mark set before.

| | Fixed sentences | With local AI |
|---|---|---|
| Points of a full answer | 15 of 20 | 19 of 20 |
| AI sentences supported by the code | | 10 of 10 |

The points were scored by an AI assistant only. The author checked the 10 sentences and found none wrong, but knew that score first, so this was not blind. [Details](../evaluation/explanations/README.md)

## Replay time

The 9 runs of one test took 12 to 55 seconds together on GitHub's machines, over 9 tests. Downloads, installs and safety checks are not included.

**Does it save a developer time? Never measured.** No such claim is made.

## API comparison

Comparing GitHub's API descriptions for 2022-11-28 and 2026-03-10 gives **68 removed** response field names over 1,020 kinds of response. GitHub's change notes name 16 of them; all 68 fit a note. The comparison also rebuilds the two rules first written by hand. [Details](../evaluation/api-files/README.md)

## AI assistance in this work

See [Development and evaluation transparency](../README.md#development-and-evaluation-transparency). In detail: an AI assistant drafted the labels and most expected replay answers; the author checked part of the labels in tests 2 and 3.
