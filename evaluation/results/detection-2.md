# The final test of the sorter

Run once, on projects nobody tuned on, under the frozen rules in `docs/detection-test-2.md`. Project names stay private, because some may be live bugs.

**Result: not shown to be better.**

- Cases: 5 confirmed, 0 leads, 25 harmless.
- "Confirmed" means confirmed by reading the code. Nothing ran, so it is not proof of a hidden failure.
- To pass, the sorter's main number must be at least 20% lower than plain search's, and lower than the old detector's. Fewer than 5 confirmed cases is too small to tell.
- Sorter: `bed70de06efa4c6751c0fcdf7a39a97b8b12cfdd`. Old detector: `2969d0e0b9f75fb931d4c51ee0f7700af53df74e`. Python 3.14.6.
- Labels sha256: `4cef00282daa69cd2db06dd328a3682d5cd150627163c45621b915af4ee8f62e`.
- Run at commit `90c27b20a219dce757ccd50eb119d40077546ca1` on 2026-12-25.
- After the rules were frozen, and before any test label, the screen was changed to count only Python cases. 2 of the 10 searches could not be read to the end.
- The owner checked the labels, then showed them to a reviewer AI for a second look, before this run and after the sorter was frozen.
- The first try stopped while it unpacked the projects, before any method ran.

**Main number:** cases a person reads before every confirmed bug is found. Lower is better. Leads are taken out.

| Method | Cases read before every confirmed bug | Average place of a bug |
|---|---|---|
| Plain search | 25.8 | 15.5 |
| Old detector | 15.8 | 9.5 |
| New sorter | 17.5 | 10.5 |

Only for information, never used to pass:

`merge_commit_sha` only:

| Method | Cases read before every confirmed bug | Average place of a bug |
|---|---|---|
| Plain search | 13.3 | 8.0 |
| Old detector | 10.0 | 6.0 |
| New sorter | 11.7 | 7.0 |

`assignee` only:

| Method | Cases read before every confirmed bug | Average place of a bug |
|---|---|---|
| Plain search | no bug | no bug |
| Old detector | no bug | no bug |
| New sorter | no bug | no bug |

| Counted as an alert | Precision | Recall | F1 | Leads flagged |
|---|---|---|---|---|
| Old detector: any alert | 5 of 18 | 5 of 5 | 0.43 | 0 of 0 |
| New sorter: 4 of 4 points | 5 of 20 | 5 of 5 | 0.40 | 0 of 0 |
