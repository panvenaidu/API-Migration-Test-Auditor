# Protocol: the "less likely" test

**Question:** does the ["less likely" group](detector-spec.md#less-likely-alerts) hold harmless cases and no confirmed ones?

**Status:** run once, on 28 December 2026. **Too small to tell** ([result](../evaluation/results/detection-3.md), [notes](../evaluation/results/detection-3-notes.md)). Its held-out cases are used up.

This page states the protocol in condensed form. The rules, pass mark and detector were fixed before the first project of this test was read.

## Cases

A **case** is one project and one field where the detector alerts.

- Projects came from the same shuffled list as the [ordering test](detection-test-2.md), continuing where it stopped.
- The target was 20 cases for `merge_commit_sha` and 10 for `assignee`.
- Archives over 500 MB, unsafe to unpack, or gone from GitHub were skipped and counted.
- Labels have the same meaning as in the ordering test, and were final before the run.

## Measure and pass mark

The test counts cases moved to "less likely". No alert is removed.

**To pass, both:** at least 1 in 3 harmless cases moved down, and no confirmed case moved down.

The first matching line gives the result:

| If | Result |
|---|---|
| Any confirmed case moved down | Not passed: remove the check |
| Fewer than 5 confirmed or 10 harmless cases | Too small to tell: keep it, marked unproven |
| Fewer than 1 in 3 harmless cases moved down | Not passed: remove the check |
| None of the above | Passed |

## Deviations

- **Not fully blind.** Another AI saw label material before the run. One label was changed before the run, after the author had flagged it. An AI had drafted the labels, so the author's own check was the only independent one.
- A rule for projects that had disappeared from GitHub was added during collection, and approved shortly after the first project was skipped.
- The handling of archives that cannot be unpacked was written down after collection had started, though it was followed from the first download.

Times and counts are in the [notes](../evaluation/results/detection-3-notes.md).

## Limits

Only projects where the detector alerts are included, so the test says nothing about missed bugs. About 30 cases is a small sample. The check cannot see code connected without an import, such as one script starting another.
