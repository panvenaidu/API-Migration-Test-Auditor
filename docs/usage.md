# Usage

Commands below use an installed `auditor` ([install](../README.md#install)). In a clone, write `uv run auditor` instead. `auditor <command> --help` lists every option.

| Command | What it does | Runs project code? |
|---|---|---|
| `audit` | Goes from a GitHub project to a report, stopping where a person must decide | Only approved tests |
| `approve` | Allows one drafted test to run | No |
| `review` | Records what a person concluded about one result | No |
| `discover` | Writes candidate tests for a folder you already have | No |
| `replay` | Runs a prepared case file in containers | Yes |
| `report` | Builds an HTML report from saved replay results | No |
| `compare` | Lists response fields that a newer API version removed | No |
| `draft-rule`, `approve-rule` | Turns one removed field into a rule | No |
| `check` | Validates rule and result files | No |

## A full audit

The same `audit` command goes as far as it can, then says what it needs. Run it again after each step. The example is [croft](https://github.com/vitali87/croft) before its fix.

### 1. Find

```sh
auditor audit work/croft --repository https://github.com/vitali87/croft --commit b0a633b261b9b9160eba612bd1351ab847433c5b
```

It downloads the project at that commit, reads it without running it, and writes one candidate and one draft for each outdated fake response. A download stops after 15 minutes, unpacking after 2, and reading and finding candidates after 10 each; a stopped audit leaves no report.

### 2. Fill in the draft

Open `work/croft/cases/<candidate>/draft.json` and fill in what static reading cannot know. The draft lists the choices and notes what to check.

| Field | Meaning |
|---|---|
| `test_id` | The test to run. Pick from `test_choices`. For croft, the last one |
| `route` | The API route the fake stands for. Pick from `route_choices`. For croft, the last one |
| `api_host` | Change it if the tests call the API at a made-up address |
| `layout`, `app_folder` | For a project whose code is not under `src/`, set `layout` to `src` and `app_folder` to its folder |
| `reviewed_failure` | Filled in later, in step 5 |

If the tests need more than pytest and the project has no `uv.lock`, add pinned packages with hashes to `work/croft/cases/requirements.txt`.

### 3. Approve

```sh
auditor approve work/croft croft-github-2026-03-10-pull-merge-commit-sha-1 --reviewer "Your name"
```

**Read the test first.** Approval allows its code to run. A later change to the draft, the project or the packages voids it. `--minutes` optionally records how long the case took you; it does not limit the run.

### 4. Replay

On x86-64 Linux with Docker, run the audit again:

```sh
auditor audit work/croft
```

Each approved test runs three ways (original, control, change), three times each, in isolated containers with a two minute limit per run. The report is written to `work/croft/report.html`.

### 5. Accept the failure reason

If the test fails without the field, the answer stays "inconclusive" until you read `omit-1.log` (the log of the first change run) in the case's `results` folder, copy the failure text into `reviewed_failure`, approve again and rerun. This stops an unrelated failure from counting.

### 6. Review

"Failure shown" is not yet a bug. Check the app's code, then record your conclusion:

```sh
auditor review work/croft croft-github-2026-03-10-pull-merge-commit-sha-1 --reviewer "Your name" --verdict confirmed_current_bug --basis "What you checked"
auditor audit work/croft
```

Verdicts: `confirmed_current_bug`, `future_migration_risk`, `test_maintenance_needed`, `not_a_bug`, `inconclusive`. The report shows your review beside the tool's answer, which does not change. A review is void if the result changes.

### Optional: local AI explanation

Install [Ollama](https://ollama.com), run `ollama pull qwen3.5:9b` (6.6 GB) and add `--explain-with-ai` to `audit`. The report marks each AI sentence. If Ollama is unavailable or a sentence fails its check, the report keeps the fixed text.

## Reading the answers

| Answer | Meaning |
|---|---|
| Suspected | A fake response is outdated. Nothing has run |
| Failure shown | The test fails once the removed field is gone. Not yet a confirmed bug |
| No problem seen | This one test still passes. It does not prove the app is safe |
| Inconclusive | The runs do not give a clear answer |
| Not supported | The tool cannot change this kind of fake response |
| Nothing to replay | No outdated fake response was found |

## Exit codes

`audit` and `discover`:

| Code | Meaning |
|---|---|
| 0 | Finished |
| 1 | Something went wrong |
| 2 | The command was typed wrong, including an invalid address, date or number. Nothing is downloaded or saved |
| 3 | Waiting for a person (`audit`) |
| 4 | **Incomplete scan:** some files or folders could not be read, so the answer does not cover them |

The terminal names the first 20 skipped; the report and `scan.json` (written by `audit`) name all. Links in a downloaded project that point outside it are left out with a message and do not count. Codes 1 and 3 come before 4.

## Find candidates in a local folder

```sh
auditor discover <folder> --repository <https address> --commit <40-character sha> --out candidates
```

The folder is only read. The address and commit are recorded in each candidate. `--out` must not already hold `.json` files. `--baseline` also prints what a plain text search would flag. `--summary scan.json` saves how much was read and what was skipped; put that file outside `--out`.

A candidate is a test to review, not a confirmed bug. Candidates marked "less likely" are listed last: no imports connect the code that reads the field to the code that asks for the new version. Whether that mark helps is unproven.

## Replay a prepared case

`replay` does not ask for approval, so run only case files you have read. From a clone, on x86-64 Linux with Docker and uv:

```sh
uv run auditor replay cases/plotroom-483/linux.json --out results
```

It succeeds only if every step gives the result recorded in the case file. Source archives, packages and the container image are pinned by digest.

On an Apple Silicon Mac, `sh cases/plotroom-483/run.sh` repeats the same case in a macOS sandbox.

## Make a report from saved results

```sh
uv run auditor report evaluation/results/replay --out report.html
```

No Docker is needed. The verdicts are copied from the saved results.

## Rules

The four rules in [`rules/github/`](../rules/github) ship with the tool. To draft a rule for another removed field, try it in a separate folder from a clone:

```sh
mkdir ../rule-try
cp -r rules/github ../rule-try/rules
uv run auditor compare 2022-11-28 2026-03-10 --revision 969698b2f8d0d511d3ed208a3868d0772d4f5df6 --folder ../rule-try
uv run auditor draft-rule has_downloads --folder ../rule-try --rules ../rule-try/rules
uv run auditor approve-rule has_downloads --reviewer "Your name" --folder ../rule-try --rules ../rule-try/rules
```

1. **Compare** downloads GitHub's API description for both versions and lists removed response fields.
2. **Draft** writes a rule for one field. Nothing uses it yet.
3. **Approve**, after you read the draft, moves it into the rules and records your name. A draft edited by hand is refused.

A draft needs exactly one change note that may fit and names the field. Of the 68 removed fields, 14 have one. 4 of these 14 already have a rule, so 10 can be drafted today. The other 54 would need a rule written by hand. The four with rules are `assignee`, `cvss`, `merge_commit_sha` and `rate`.

Without `--folder` and `--rules`, the rule goes into `rules/github/` of your clone. An installed copy cannot change its own rules; pass your own folder with `--rules`.
