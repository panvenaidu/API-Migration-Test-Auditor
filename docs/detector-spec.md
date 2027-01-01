# How detection works

Detection reads a Python project without running it. For each rule (a response field removed in a given API version), it raises an alert when all of these are true:

1. The app asks for that API version or a newer one.
2. The app reads the removed field and names the field's API route.
3. A test's fake response still supplies the field.

It writes one candidate record for each such fake response. A candidate is a test to review, not a confirmed bug. Code: [`detector.py`](../src/auditor/discover/detector.py).

## What is read

- `*.py` files, parsed with `ast.parse`, and `*.json` files, parsed with `json.loads`. Nothing is imported or executed.
- `.git`, `node_modules`, `site-packages` and virtual environments are skipped.
- A file is skipped, and listed in the candidate's coverage gaps, if it is a link, over 1 MB, not UTF-8, unparsable, or has a name that is not UTF-8.
- A **test file** is one under a `tests`, `test` or `fixtures` folder, or named `test_*.py`, `*_test.py` or `conftest.py`. Everything else is app code.

Python files are parsed by the Python that runs the tool, which is why the tool needs Python 3.14 or newer.

## Signals

The field name is the last part of the rule's field path. The route segment is the last fixed part of the rule's route, such as `pulls`.

| Signal | Where | What matches |
|---|---|---|
| Version | App code | A GitHub API version in a string, such as `2026-03-10` |
| Field read | App code | `"<field>"` or `.<field>` |
| Route | App code | A string with the route segment between `/` or `?` |
| Fake response | Test files | A dictionary key, a keyword argument or a JSON object key equal to the field |

Signals are gathered across the whole project, because the version is often set in one file and the field read in another.

## Less likely alerts

If no chain of imports connects the code that reads the field with the code that names the newest version, the candidate is marked "less likely" and listed last. It is never dropped. In a large, highly connected app this check removes little. Its test had [too few cases to judge it](results.md#test-3-less-likely-alerts-30-cases-3-confirmed-27-harmless), so it is unproven.

## Known blind spots

- Signals are text. Detection cannot tell whether the version is really sent in the request, or whether the field read belongs to that route's response.
- A fake may stand for another endpoint that still returns the field.
- Only the exact field name is matched; nesting is ignored.
- A fake built step by step (`answer["x"] = ...`, `setdefault`, `dict([...])`) or held as JSON text inside a Python string is not seen.
- A route never written as text, or a version set outside the code (for example in an environment variable), is missed.
- Only Python and JSON are read.

## Plain-search baseline

`auditor discover --baseline` also reports what a word search for the field in test files would flag. Both read the same files, so the two can be compared.

## Ordering experiment

[`sorter.py`](../src/auditor/discover/sorter.py) ranks cases by a score instead of alerting. It is kept so its [test](detection-test-2.md) can be checked, but `discover` does not use it: it was not shown to be better.
