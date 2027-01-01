# Removed fields, from GitHub's own API files

GitHub publishes one file per API version that describes every answer. We compare the files for `2022-11-28` and `2026-03-10`. A field that only the older file has was removed.

| File | What it is |
|---|---|
| `comparison.json` | Every removed field, where it was, and how that fits GitHub's change notes. It names the exact files and their sha256 |
| `drafts/` | Rules that wait for a person's yes. None at the moment. No other part of the tool reads this folder |
| `approvals/` | Who approved which rule. Made by `auditor approve-rule` |

To repeat it:

    uv run auditor compare 2022-11-28 2026-03-10 --revision 969698b2f8d0d511d3ed208a3868d0772d4f5df6

## Result, 23 December 2026

- 1,020 kinds of successful answer compared. 68 field names were removed.
- All 12 notes about a removed answer field are found.
- A 13th note also removes fields. Note 7 is about an old answer format, and it takes away `master_branch` and `user`. The early check had missed this.
- Every one of the 68 fields fits at least one note. So we found **no removed field that GitHub never announced**. Its notes do miss some of the endpoints.
- 52 of the 68 are not named by any note. All of them, and 2 more, belong to note 20, which only says "repository detail fields" of 8 migration endpoints.
- Both hand-written rules are rebuilt. `rate` is identical. For `merge_commit_sha`, the 2 endpoints of the rule are among the 14 found.

A second method agrees: comparing the 1,026 shared building blocks of the two files directly found no removed field that this comparison lacks.

## Where the notes and the files differ

Counted in endpoints.

| Field | Note | In the files | In the note | In both |
|---|---|---|---|---|
| `rate` | 1 | 1 | 1 | 1 |
| `use_squash_pr_title_as_default` | 5 | 74 | 71 | 68 |
| `authorizations_url` | 6 | 1 | 1 | 1 |
| `master_branch` | 7 | 74 | 76 | 68 |
| `user` | 7 | 5 | 76 | 5 |
| `history` | 8 | 10 | 10 | 10 |
| `forks` | 8 | 18 | 10 | 10 |
| `secret_scanning_push_protection_custom_link_enabled` | 10 | 2 | 2 | 2 |
| `has_downloads` | 12 | 138 | 131 | 129 |
| `hub_url` | 18 | 1 | 1 | 1 |
| `cvss` | 19 | 13 | 13 | 13 |
| `merge_commit_sha` | 22 | 14 | 20 | 11 |
| `assignee` | 24 | 48 | 42 | 42 |
| `bundle` | 26 | 5 | 5 | 5 |

Note 7 covers several changes, so its 76 endpoints are not all about one field. `forks` has 8 more because note 20 removes a different `forks` from migration answers.

- **Only in the note, `merge_commit_sha`:** 9 event endpoints. The older file never had the field there.
- **Only in the note, `has_downloads` and `use_squash_pr_title_as_default`:** 2 enterprise endpoints are not in GitHub's github.com file at all. For the second field, the older file also lacks it on 1 team endpoint.
- **Only in the files:** endpoints such as issue relations and code scanning alerts, which the notes do not list.

`comparison.json` has the reason for every endpoint.

## The first approved rule: `assignee`

The owner approved it on 23 December 2026. It is now in `rules/github/`.

48 endpoints, all but 6 also in GitHub's note. It is the rule that the second detection test needs.

**What it does to today's detector,** on the 4 known projects, broken and fixed versions:

| | Before | With `assignee` |
|---|---|---|
| Alerts for the 2 older rules | 34 | 34, the same |
| Alerts for `assignee` | none | 60, all in Plotroom (30 in each version) |

**All 60 are wrong.** Plotroom's GitHub code already reads the newer `assignees`. Of the 30 in each version, 26 are in tests for its own to-do files, which use the same word. The other 4 are a test helper's argument called `assignee`, which fills `assignees`. The rule is right, but today's detector only matches the word. Nothing was tuned here. The next detector round tried to sort such alerts, and its sorter was not shown to be better ([result](../results/detection-2.md)).

## The second approved rule: `cvss`

The owner approved it on 24 December 2026, for the new projects of M3. It covers 13 endpoints, the same ones as GitHub's note. On the 4 known projects, broken and fixed versions, it gives no alert.

## Limits

- Only removed fields in successful JSON answers. Not status codes, changed types, removed values or request fields.
- If an answer has several forms, a field that only one form lost is not reported.
- A place under a key that changes, such as a digest, is found but cannot be written as a rule. This affects 2 of the 5 `bundle` endpoints.
- A draft needs exactly one note that may fit, and that note must name the field. 14 of the 68 fields qualify. 4 of these already have a rule (`assignee`, `cvss`, `merge_commit_sha`, `rate`), so 10 can be drafted today. The other 54 would need a rule written by hand.
- On `/`, the route check of today's detector matches almost any path, so rules for `hub_url` and `authorizations_url` would add noise.
- The files say what GitHub documents. Three of the four rules were also checked once against the live API, on 27 December 2026, with our own pull request and rate limit: version 2026-03-10 sent no `merge_commit_sha`, no `assignee` and no `rate`, and 2022-11-28 sent all three. `cvss` and the other fields were not checked live.
