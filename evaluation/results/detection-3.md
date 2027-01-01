# The third detection test: the "less likely" group

Run once, on projects nobody tuned on, under the frozen rules in `docs/detection-test-3.md`. Project names stay private, because some may be live bugs.

**Result: too small to tell.** The check stays, marked as unproven. Nothing is claimed.

- Cases: 3 confirmed, 0 leads, 27 harmless. A case is one project and one field where the detector alerts.
- "Confirmed" means confirmed by reading the code. Nothing ran, so it is not proof of a hidden failure.
- The test counts cases that move to "less likely". It does not count single alarms, and no alarm is removed.
- To pass, no confirmed case may move down, and at least 1 in 3 harmless cases must. With fewer than 5 confirmed or 10 harmless cases it is too small to tell, unless a confirmed case moved down.
- Labels sha256: `797285eb19f95d2743d0824997070f2a16237054e8946de20e889cb663dfcab0`.
- Cases found with the detector of commit `24062005383959ba45eabb7d668339794ea4a10a`. Python 3.14.6.
- Run at commit `dbfff5c9faf95bf4e1b5fd9bc4d136c603ad6e26` on 2026-12-28.

| Cases | Confirmed moved down | Harmless moved down | Leads moved down | Confirmed, of all cases | Confirmed, of the likely ones |
|---|---|---|---|---|---|
| All | 0 of 3 | 8 of 27 | 0 of 0 | 3 of 30 | 3 of 22 |
| `merge_commit_sha` | 0 of 3 | 7 of 17 | 0 of 0 | 3 of 20 | 3 of 13 |
| `assignee` | 0 of 0 | 1 of 10 | 0 of 0 | 0 of 10 | 0 of 9 |

Leads are not in the last two columns, and never decide the result.

**What the confirmed cases do without the field:** crash 1, different result 2, lost safety check 0, slower fallback 0.

**How the cases were found:** 975 projects of the saved list, from number 525 on. 0 left out by the rules, 55 too large, 1 could not be unpacked, 6 gone from GitHub, 913 read. 883 of those had no alert.
