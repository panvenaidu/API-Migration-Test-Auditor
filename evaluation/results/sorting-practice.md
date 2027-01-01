# Practice results for the sorter

Raw counts from 24 December 2026, under the frozen rules in `docs/detection-test-2.md`. These are practice cases, used to choose the changes. **They are not the score.** Project names are withheld.

- Cases: 10 real projects, 5 for each field. 2 confirmed, 8 harmless, 0 leads. Both confirmed cases are about `merge_commit_sha`.
- "Confirmed" means confirmed by reading the code. Nothing ran, so it is not proof of a hidden failure.
- Labels: drafted by a separate session before any method ran. The owner checked both confirmed cases and 5 harmless ones.
- Practice file sha256: `c58a44f7000e625d62d2203dcfcc101c4f0001a7e2d934b64ca2fbc7e4092f92`.
- Measured with all four changes at commit `a741c00`, on Python 3.14. The dropped change is only in that commit.
- Measured again on 25 December after the owner's review found mistakes in the kept changes. Same 10 cases, same rule: every number is the same, before and after. So practice does not show that the fixes help. The made-up examples in `tests/test_sorter.py` do.

**Main number:** cases read before every confirmed bug is found. Lower is better.

| Method | Main number | Average place of a bug | Decision |
|---|---|---|---|
| Plain search | 7.3 | 5.5 | |
| Old detector | 8.0 | 5.5 | |
| Sorter with today's three signals | 7.0 | 5.2 | Start |
| + version inside longer text | 5.3 | 4.0 | Kept: better |
| + version set by a library | 5.3 | 4.0 | Kept: no worse, unproven on real code |
| + the app must read the field | 5.3 | 4.0 | **Dropped**: the rules ask for a gain, and there was none |
| + the read is near the request | 4.7 | 3.5 | Kept: better, measured without the dropped change |

- On the 4 development cases, no change lowers any point.
- **Within `merge_commit_sha` alone** the final sorter needs 4.0 cases, the same as plain search. All 5 cases get full points. The whole gain comes from moving `assignee` cases down.
- With 2 bugs in 10 cases, one case moves these numbers a lot. They do not show that the sorter is better.
- Practice has no real `assignee` bug, so it cannot show whether a change helps to find one.

To repeat it, with the private practice file and an empty folder. The script refuses any file with another sha256:

    uv run python evaluation/sorting.py --labels practice.json --cache /some/empty/folder
