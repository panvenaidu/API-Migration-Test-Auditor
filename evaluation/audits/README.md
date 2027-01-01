# Audits

Known projects first, then [new projects](#new-projects).

## Known projects

Four runs of `auditor audit`: croft and Plotroom, each before and after its real fix. Both are development examples that were already replayed (`cases/`). Do not count them in accuracy results.

Each folder holds what static reading found, the drafts, and the owner's approvals. The project archives are not stored. They are downloaded again and must match the recorded digest. To run one, on x86-64 Linux with Docker:

    uv run auditor audit evaluation/audits/croft-broken

The owner approved these tests on 23 December 2026. An AI assistant prepared the drafts. The approval notes are abridged here. The reviewer, date and input hashes are unchanged. The accepted failure text comes from the earlier replays of the broken versions.

### Expected answers

Written on 23 December 2026, before any of these runs.

| Audit | Test | Expected | Why |
|---|---|---|---|
| croft-broken | the known test | failure shown | It is the known bug |
| croft-fixed | none | nothing to replay | The fix removed the field from the app and from the fake answer |
| plotroom-broken | the known webhook test | failure shown | It is the known bug |
| plotroom-broken | the merge test | no problem seen | On a normal poll the app asks GraphQL for the merge commit, and this fake answers |
| plotroom-fixed | the known webhook test | inconclusive | The fixed app asks GraphQL, but this old fake answers 503. The test then fails because of the fake, not the app |
| plotroom-fixed | the merge test | no problem seen | Same reason as in the broken version |

The merge test is the same in both versions and never touches the bug. Its "no problem seen" is about that one test, and says nothing about the fix.

### Reproducing the Plotroom merge test

Both versions require SQLite 3.51.3 or later and use `epic4.invalid` as a stand-in for GitHub. The saved drafts use Python 3.14 with SQLite 3.54.1 and set `api_host` to that address. The results below use the third attempt. The first two were inconclusive because the initial image lacked the required SQLite version and the next run did not intercept the test host. The expected outcomes stayed the same.

### Actual answers

Each step ran three times. The records are in [evaluation/results/audit](../results/audit/README.md).

| Audit | Test | Expected | Actual |
|---|---|---|---|
| croft-broken | the known test | failure shown | failure shown |
| croft-fixed | none | nothing to replay | nothing to replay |
| plotroom-broken | the known webhook test | failure shown | failure shown |
| plotroom-broken | the merge test | no problem seen | no problem seen |
| plotroom-fixed | the known webhook test | inconclusive | inconclusive |
| plotroom-fixed | the merge test | no problem seen | **inconclusive** |

The last prediction was wrong. The test passes in every run, but without the field the app uses the fake answer 122 times instead of 118. Our rule calls that inconclusive, because the two steps are no longer a fair comparison. The rule was not changed to get the expected answer.

These are 6 answers from 2 hand-picked projects, not an accuracy score. The minutes of human work were not measured, because an AI assistant filled in the drafts.

## New projects

Real projects the tool was never used on before. An AI assistant searched GitHub and picked them by hand, so they say nothing about accuracy. The owner approved one test from each on 24 December 2026. An AI assistant filled in the drafts.

Both ask GitHub for version `2026-03-10`, and both have a fake answer that still holds `cvss`, which that version removed.

### Expected answers for the new projects

Written on 24 December 2026 from reading the code, before any of these runs.

| Audit | Test | Expected | Why |
|---|---|---|---|
| java-dependency-analyzer | `test_scan_returns_vulnerabilities` | no problem seen | The app takes the `severity` label first, then the new `cvss_severities`. The old `cvss` is only its last choice (`_extract_severity` in `ghsa_scanner.py`), and this fake has the label |
| ogayn | `test_source_profile_and_release_advisory_mapping_are_explicit` | no problem seen | The app copies `cvss` into a stored record if it is there. Nothing else reads it |

### What a person had to fill in

| | java-dependency-analyzer | ogayn |
|---|---|---|
| Test | Picked 1 of 8 | Found by the tool |
| Route | `/advisories`, from `_GHSA_API_URL` | Checked by the tool while the test runs |
| Address | Not needed | `api.github.test`, which the test gives the app as `api_base_url` |
| Packages | 23, with the versions and hashes of its `poetry.lock` | 40. It has no lockfile, so we took what its `pyproject.toml` allows on the day of the commit |
| pytest plugin | `pytest_httpx` | `pytest_asyncio.plugin` |
| Python | 3.14, the default | 3.11, because the project refuses newer versions |
| App folder | The project folder | `event_intelligence/src`. The tool only knew `src`, so drafts now have an `app_folder` field |

- For java-dependency-analyzer the tool also suspects 6 other fake answers. Only the approved test runs, so they stay "suspected".
- Its test gives the app its own HTTP client, so the version header is not sent in the test. The app sends it in normal use (`GhsaScanner.__init__`).

### Actual answers for the new projects

Each test ran three times per step on GitHub Actions. The records are in [evaluation/results/audit](../results/audit/README.md).

| Audit | Expected | Actual | Runs |
|---|---|---|---|
| java-dependency-analyzer | no problem seen | no problem seen | All 9 passed. The fake answer was used once in every changed or control run |
| ogayn | no problem seen | no problem seen | All 9 passed. Same count, and the tool saw the real route and version |

The 4 known projects gave the same answers as before in this run.

**Interpreting these results**

- The tool stays quiet on 2 real apps that asked for the new version and do not need the field.
- Each answer is about one test. Neither test checks what the app does with `cvss`. That the apps do not need it comes from reading their code.
- With a dictionary fake, such as java-dependency-analyzer's, the count says that the fake was made, not that the app read it. The test's own checks on the parsed result show that it was read.
- Both are "unaffected". A tool that never finds anything would give the same two answers.
- The minutes of human work were not measured, because an AI assistant filled in the drafts.

2 hand-picked projects, one test each, are not an accuracy score.
