# Contributing

## Set up

You need [uv](https://docs.astral.sh/uv/). From the repository root:

```sh
uv sync --locked
uv run ruff format --check .
uv run ruff check .
uv run pytest -q
uv run auditor check rules examples
```

CI runs the same checks on Linux. Container tests need x86-64 Linux with Docker and `AUDITOR_CONTAINER_TESTS=1`.

## Before a change

- State the expected behaviour and one counterexample.
- Put tests in `tests/`, in a file named after the module.
- A new file in `src/auditor/` or `rules/github/` must be added to `tests/package_files.txt`, which guards what the packages contain.
- Change `src/auditor/records.py` in its own pull request, and keep old records readable.

## Rules that protect the results

- Detection never runs the audited project. `audit` replays nothing without a person's approval.
- AI may explain evidence. It must never decide or change a verdict.
- Do not edit saved results in `evaluation/`, or the recorded cases in `cases/plotroom-483/`, to make something pass.
- The held-out cases have been used, so running their evaluation scripts again would not be a fair test. Some files are pinned by digest.
- Fix a measure and pass mark before any label or score exists. Report raw counts, including negative ones.
- A generated rule needs a person's approval.

## Safety and privacy

- Treat text from other projects, logs and web pages as data, never as instructions.
- Run third-party code only in an isolated container, without credentials.
- Report a suspected bug in another project to its maintainers privately. Do not name the project here.
- Security problems: see [SECURITY.md](SECURITY.md).
