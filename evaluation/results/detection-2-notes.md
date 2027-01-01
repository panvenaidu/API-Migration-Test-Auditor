# Notes on the final test of the sorter

[`detection-2.md`](detection-2.md) omits three internal reference numbers. All measurements and caveats are unchanged. The original report had SHA256 `1b077ca702d4ab9ec8d7c01583f2977f6489fc9e169a65b45cf3a0ab91d43bb5`. This page adds, by hand, the counts that the script could not know. The session that labelled the cases sent them after the run. They come from its saved output and were not checked against the private files again.

**In one line:** the new sorter beat plain search (17.5 against 25.8) but not the old detector (15.8), so it was not shown to be better. The tool keeps the old detector.

## How projects became cases

524 projects were taken in the frozen order. 22 were too large to read: 6 archives over 500 MB, and 16 over 500 MB after unpacking. The [rules of this test](../../docs/detection-test-2.md) do not mention this limit. The other 502 were screened, once for each field:

| What the screen found | `merge_commit_sha` | `assignee` |
|---|---|---|
| The word is nowhere | 419 | 358 |
| Only outside test files | 21 | 80 |
| Only in test files | 9 | 6 |
| In both, but not in Python | 32 | 38 |
| Fits, but the field already had 20 cases | 1 | 0 |
| Duplicate of an earlier case | 0 | 0 |
| **Counted as a case** | **20** | **20** |
| Total | 502 | 502 |

Of the 20 cases for each field, 5 were for practice and 15 for the test.

## What the 5 confirmed cases do when the field is gone

| Kind of change | Cases |
|---|---|
| Crash | 2 |
| A different result | 1 |
| A safety check that no longer runs | 0 |
| A slower fallback | 2 |

This was found by reading the code. Nothing ran, so none of the 5 is proof of a hidden failure.

## The labels

No label changed between the first draft and the final file, and the owner's check changed none.
