# A made-up project in two versions

Made up for the tests of `auditor audit`. It is not a real project and has never had a real bug. Do not count it in any result.

`shipper` announces a merged pull request. It asks for GitHub API version 2026-03-10, which no longer sends `merge_commit_sha`.

- `broken` reads only `merge_commit_sha`.
- `fixed` falls back to the pull request's events, which still name the merge commit.

The test file is the same in both. The expected answers, written before the first run:

| Test | broken | fixed | Why |
|---|---|---|---|
| `test_announces_the_merge` | failure shown | no problem seen | Only the fixed app has another source |
| `test_shows_the_title` | no problem seen | no problem seen | It uses the fake but never needs the field |
| `test_an_unused_answer` | inconclusive | inconclusive | The fake is never built, so nothing is tested |
