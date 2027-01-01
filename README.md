# API Migration Test Auditor

**Finds passing tests that may hide API migration bugs behind outdated mock responses.**

**[Live project website](https://api-migration-test-auditor.vercel.app/)** · **[Watch the 90-second demo](https://api-migration-test-auditor-demo.vercel.app/)**

[![checks](https://github.com/panvenaidu/API-Migration-Test-Auditor/actions/workflows/checks.yml/badge.svg)](https://github.com/panvenaidu/API-Migration-Test-Auditor/actions/workflows/checks.yml)
![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

## The problem

A test can use a saved response in place of a real API call. When a new API version removes a field, the fake keeps sending it:

| Field in the pull request response | Real API, new version | Fake response in the test |
|---|---|---|
| `merged` | `true` | `true` |
| `merge_commit_sha` | **removed** | `"bbbb…"` |

The app can now fail for its users while the old test still says **passed**. Nothing in the test run shows that the fake is out of date.

The auditor finds such tests, runs them again with the removed field taken out, and shows what happens.

## A real example

[GitHub REST API version 2026-03-10](https://docs.github.com/en/rest/about-the-rest-api/breaking-changes) removed `merge_commit_sha` from pull request responses. The open source project Plotroom asked for that version, but its [fake GitHub](https://github.com/mgd43b/plotroom/blob/e2477dfc5a7039932123298c4bba223513aee326/tests/test_outside_merge.py#L450-L455) still sent the field. A [test](https://github.com/mgd43b/plotroom/blob/e2477dfc5a7039932123298c4bba223513aee326/tests/test_merge_audit_and_commit_reads.py#L443-L473) expecting that a merge gets a review passed.

| Run | What changes | Result |
|---|---|---|
| **Original** | Nothing | Passed |
| **Control** | The fake response goes through the auditor, nothing removed | Passed |
| **Change** | The same, with only `merge_commit_sha` removed | **Failed**: expected one review, found none |

The control run shows that the auditor itself does not break the test, so the missing field made the difference. The maintainer had already [fixed this bug](https://github.com/mgd43b/plotroom/pull/483): the project's new tests fail on the old app and pass on the fixed one.

## How it works

```mermaid
flowchart LR
    A["Project at one commit<br>+ removed fields"] --> B["Find outdated<br>fake responses<br><i>static, nothing runs</i>"]
    B --> C{"A person<br>approves the test"}
    C --> D["Replay in an isolated<br>container: original,<br>control, change"]
    D --> E["Report with<br>evidence"]
    E --> F{"A person decides<br>if it is a bug"}
```

- **Rules from GitHub's own API files.** Compares two API versions and lists every response field that was removed.
- **Static detection.** Reads Python and JSON files, without running the project.
- **Human approval.** `audit` runs nothing until a person approves that exact test. Changing the draft, source archive or requirements invalidates the approval.
- **Controlled replay.** Original, control and change runs, three times each, in a container with no network and no credentials.
- **Deterministic verdicts.** Fixed rules compare the runs. Any doubt gives "inconclusive".
- **Evidence-backed HTML report.** Each explanation sentence names its evidence.
- **Optional local AI.** A model on your computer can add what the app does with the field. It never sees or changes the verdict.

More detail: [architecture](docs/architecture.md) and [how detection works](docs/detector-spec.md).

## Results

| Question | Measured |
|---|---|
| Does replay reproduce the hidden failure in known bugs? | 4 of 4 selected bugs. Their maintainers had already fixed them, and they were used to build the tool |
| Do replay outcomes match what was written down beforehand? | 9 of 10, on projects picked by hand. The tenth was "inconclusive" |
| Do saved replays repeat? | Version 0.1.0 reproduced the outcomes in all 110 saved records across 11 replays. [What the comparison checks](docs/results.md#repeatability) |
| Is the right change note in the top 3? (search experiment, not part of an audit) | 24 of 26 questions by meaning, 21 of 26 by keywords. AI wrote the questions. A "no note fits" cutoff failed |

### Detection tests

Three small one-time tests. "Confirmed" means confirmed by reading the code; nothing ran.

| Test | What it showed |
|---|---|
| **1** | Compared the detector with plain text search on 22 projects. On the 17 settled ones, 6 of 9 detector alerts were right and it found 6 of 8 confirmed cases. Plain search: 8 of 13 and 8 of 8. The projects had been found by searching for the field name, which favors plain search. The detector also alerted on 4 of the 5 unsettled projects |
| **2** | Compared three reading orders on 30 cases. To reach all 5 confirmed cases, a person reads about 17.5 cases with a new order, 15.8 with the detector in use and 25.8 with plain search. The new order was dropped. 5 of the detector's 18 alerts were confirmed, and no confirmed case was missed. Not fully blind |
| **3** | Checked if a "less likely" group holds only harmless cases. Of 30 cases with an alert, 3 were confirmed and 27 were harmless. The detector moved 8 harmless cases and no confirmed cases into that group. The test needed at least 5 confirmed cases, so it was too small to tell. Not fully blind |

Each test asked a different question and chose its cases in a different way, so these numbers are not comparable accuracy scores.

**Detection is a first filter, not a verdict**, which is why every alert needs a replay and a person. [Method, all numbers and caveats](docs/results.md).

## Install

You need [git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/getting-started/installation/) and a network connection. uv downloads Python 3.14 or newer if you do not have it.

```sh
uv tool install git+https://github.com/panvenaidu/API-Migration-Test-Auditor
auditor --version
```

If `auditor` is not found, run `uv tool update-shell` and open a new terminal.

| Step | Needs |
|---|---|
| Find outdated fake responses, write reports | macOS or Linux |
| Replay tests | x86-64 Linux with Docker |
| AI explanations (optional) | [Ollama](https://ollama.com) |

## Quick start

Audit [croft](https://github.com/vitali87/croft) at a commit from before it fixed the bug. croft is mostly Rust; the test concerns its Python release script (the demo video calls it a Python project). This downloads the code and only reads it:

```sh
auditor audit work/croft --repository https://github.com/vitali87/croft --commit b0a633b261b9b9160eba612bd1351ab847433c5b
```

```text
croft-github-2026-03-10-pull-merge-commit-sha-1: suspected. A person must fill in: test_id, route.
report: work/croft/report.html
```

Open `work/croft/report.html` in a browser. "Suspected" means a fake response still has a removed field and nothing has run yet. The command exits with code 3 because it is waiting for you.

To approve and replay the test, follow the [usage guide](docs/usage.md#a-full-audit).

### Try it without downloading a project

From a clone, these run on small made-up and saved data:

```sh
git clone https://github.com/panvenaidu/API-Migration-Test-Auditor
cd API-Migration-Test-Auditor
uv sync --locked
uv run auditor discover tests/fixtures/discover/positive --repository https://github.com/example/app --commit 0000000000000000000000000000000000000000 --out candidates
uv run auditor report evaluation/results/replay --out report.html
```

```text
github-2026-03-10-assignee: 0 candidates
github-2026-03-10-cvss: 0 candidates
github-2026-03-10-pull-merge-commit-sha: 1 candidates
github-2026-03-10-rate-limit-rate: 0 candidates
report.html: 4 cases
```

`report.html` shows the saved replays of the four known bugs:

![Part of the HTML report: the three replay runs of one case](docs/images/report.png)

## Supported API changes

Response fields in GitHub's REST API description for version 2022-11-28 that are gone in 2026-03-10:

| Field | Endpoints covered by the rule | Tried on real projects |
|---|---|---|
| `merge_commit_sha` | 2 of the 20 in GitHub's note | Yes |
| `cvss` | 13 of the 13 in GitHub's note | Yes, 2 projects. The one test run in each still passed |
| `assignee` | 48 | Detection only |
| `rate` (rate limit) | 1 of 1 | Detection only |

GitHub's note lists 20 endpoints for `merge_commit_sha`; this rule covers only 2 of them. Other fields can be drafted from GitHub's API files and then approved by a person ([usage](docs/usage.md#rules)).

## Limitations

- One API (GitHub), one kind of change (removed response fields), one language (Python).
- The app must read the field under its exact name.
- Replay supports fakes built with `httpx.MockTransport`, and dictionaries in Python test code. Other mocking libraries are not supported.
- "No problem seen" covers one test. It does not prove the app is safe.
- Only `.py` and `.json` files are read. Any that cannot be read are named, and the run ends with exit code 4 (incomplete scan) unless something else comes first.
- An alert is a suspicion until replayed and reviewed. Many alerts are harmless.
- A person fills in part of each test draft. Time savings were not measured.
- All reproduced bugs involve one field, `merge_commit_sha`, and were known before.
- Fixed versions of real projects have not yet given a clean "no problem seen".
- Small samples; nobody outside the project is known to have tried it.

## Security

Finding never runs the audited project. A replay does, so **read the test before you approve it**. It runs in a container without network, credentials or extra privileges, and the isolation is checked before each step. A container is not enough for unknown or hostile code, and there has been no external security audit. See [SECURITY.md](SECURITY.md).

## AI and search

The verdict comes from fixed rules, never from a model. AI is optional and only describes what the app does with a field. Search by meaning was measured as a separate experiment and is not part of an audit. [Details](docs/ai.md).

## Built with

Python 3.14 · Pydantic · idna · HTTPX and pytest (replay) · Docker · GitHub Actions · uv and Ruff. Optional: Ollama.

## Development

```sh
uv sync --locked
uv run pytest -q
uv run auditor check rules examples
```

Container tests are skipped unless Docker is available and `AUDITOR_CONTAINER_TESTS=1` is set. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Documentation

| Page | Contents |
|---|---|
| [Usage](docs/usage.md) | Every command, the approval steps, exit codes |
| [Architecture](docs/architecture.md) | Data flow, replay, verdict rules, design choices |
| [How detection works](docs/detector-spec.md) | Signals and known blind spots |
| [Results](docs/results.md) | Every measurement and its method |
| [AI and search](docs/ai.md) | What was tested, and why AI cannot decide |
| [Related work](docs/related-work.md) | Other tools and research, and when to use them instead |
| [Changelog](CHANGELOG.md) | Released versions |

## Development and evaluation transparency

This project was developed with AI coding assistants, which contributed most of the implementation and helped prepare evaluation questions and labels. I defined the project objectives, established the evaluation rules, approved test execution and made the final decisions. Two detection evaluations were not fully blind because an AI reviewer had access to label material before scoring. Audit verdicts are determined by deterministic rules.

## License

[MIT](LICENSE). Change notes from GitHub Docs, GitHub's REST API description, fonts and quoted lines from other projects belong to their owners. See [third-party notices](THIRD_PARTY_NOTICES.md).
