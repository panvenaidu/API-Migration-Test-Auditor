# Made-up detector fixtures

Every project in this folder is made up for the detector tests. None is taken from a real project.
Each is a tiny project folder: app code in `app/` and tests in `tests/`. The detector reads them as
text and never runs them. `tests/conftest.py` stops pytest from collecting them.

| Fixture | What it shows | Expected |
|---|---|---|
| `positive` | App asks for 2026-03-10, reads `merge_commit_sha` from a pull, and a test still fakes it | 1 candidate |
| `old-version` | The same, but the app asks for 2022-11-28, which still has the field | none |
| `app-only` | The app reads the field, but no test fakes it | none |
| `comment-only` | The field is named only in comments, in app and test | none |
| `rate-word` | `rate` is an ordinary word (`self.rate`, `retry_rate`, `{"rate": 3}`) and there is no `rate_limit` route | none for the rate rule |
