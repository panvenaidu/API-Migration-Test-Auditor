# What does each step of the tool add?

**Question:** on the same projects, how much does a person still have to look at after plain search, after the detector, and after the replay?

This page is a small part of measuring the whole tool. It is a look at projects we already know, not a test of accuracy.

## The rules

Written on 27 December 2026, before `compare.py` existed and before anything was counted. They do not change after this.

**Changed on 1 January 2027, after the count:** the page now counts public projects only, and the totals were added up again. No other number changed.

**What was known before.** The replay answers of all these projects were known. For the four projects with a saved audit, the detector's candidates were known too. Nobody had counted what plain search finds in any of them. So this cannot be a blind test, and its numbers are not accuracy scores.

**Projects.** This page counts public projects only: every one whose test was already approved and replayed, at the version before a fix.

- croft, Plotroom, bolens/.github and ARSI: the app is affected. The maintainers fixed each bug themselves.
- java-dependency-analyzer and OGAYN: not affected, by reading the code. Written down before their replays.

The fixed versions of croft and Plotroom are counted apart. The projects of the three detection tests are never used here.

**One API change for each project:** the removed field that its replay was about.

**The three ways**

| Way | What it does | What a person still has to open |
|---|---|---|
| 1. Plain search | Every line in a test file that holds the field's name (`baseline()` in the detector) | Each file with such a line |
| 2. Detector | Adds: the app asks for the new version, and reads the field | Each candidate. "Less likely" ones are counted apart |
| 3. Detector and replay | Adds: an approved test runs with and without the field | Each replayed test that says "failure shown" or "inconclusive", and each candidate that nobody replayed |

**What is counted,** for each project and way: does it point at the project, and how many files, candidates or tests are left for a person. Then in all: affected projects kept, affected projects lost, and projects that are not affected but still need a person.

**A project is settled by the replay** only if every one of its candidates was replayed. If not, we say how many are open.

**Time.** The seconds that search and the detector need on one computer, and the saved seconds of the replay runs. Machine time only.

**Not measured here:** the minutes of a person. That needs a person with a clock. No number for "time saved" may come from this page.

**No new run.** The replay answers come from the saved records. Reading the projects again runs none of their code.

## Results

Counted on 27 December 2026. All numbers: [results.md](results.md). To repeat it: `uv run python evaluation/steps/compare.py`. This writes over `results.md`, also over its note about the hand edit.

| Way | Affected projects kept | Not affected, but still open | Left for a person |
|---|---|---|---|
| 1. Plain search | 4 of 4 | 2 of 2 | 19 files |
| 2. Detector | 4 of 4 | 2 of 2 | 27 candidates |
| 3. Detector and replay | 4 of 4 | 1 of 2 | 24 tests or candidates |

**The three numbers on the right cannot be compared with each other.** They count different things:

- **19 files:** a person opens the whole file and reads every place where the word stands.
- **27 candidates:** one fake answer each, with its line, the app line that reads the field, and the reason. One file can hold several.
- **24 tests or candidates:** what is still open after the replay. A test with "failure shown" comes with its result. A candidate without a replay is as open as before.

So a bigger number does not mean more work, and a smaller one does not mean less. Work is measured in minutes of a person, and nobody has measured them.

**What we learn**

- **No step lost an affected project.** All 4 are still there at the end.
- **The detector left no project out here,** not even the 2 that are not affected. Whether it can tell projects apart is another question. For that, see the [first detection test](../results/detection.md) and the [second one](../results/detection-2.md).
- **Only the replay showed something.** It showed a hidden failure in all 4 affected projects. Search and the detector cannot do that: they only say where to look. This line was not planned in the rules. It follows from the table of each project.
- **20 of the 27 candidates have no replay.** 7 were replayed, because a person has to choose and approve each test. How much work the other 20 would be is not known.
- **The replay settled 1 of the 2 projects that are not affected.** In the other one, 6 more candidates were never replayed.
- **The fixed versions:** croft has nothing left. Plotroom still has 15 open things. Its fake answers still hold the old field, and both replays were inconclusive.
- **Machine time is small, and it is not a person's time.** Each number means something else:

| Time | Value |
|---|---|
| Search or detector, for one project | Less than a second, after about 5 seconds or less of reading |
| Replay of one test: its 9 runs together | 12.42 to 54.81 seconds, over 9 tests |
| Replay of one project: all its tests together | 12.42 to 101.68 seconds. Both Plotroom versions have 2 tests |
| Start and removal of the container | Included in each run, not recorded apart |
| Download, install, and the check of the container before each step | Not included, not recorded |
| A person's hands-on time | **Not measured** |

**Corrected on 27 December 2026,** after a second check of the records: this page said "9 to 51 seconds, without the start of the containers". Both parts were wrong. 51 was the average of Plotroom's two tests (101.68 / 2), and the recorded time does include starting the container. The records did not change.

**Limits:** 6 hand-picked projects, with known answers. All 4 bugs were chosen because they were known. Files, candidates and tests are different units. The minutes of a person are not measured.
