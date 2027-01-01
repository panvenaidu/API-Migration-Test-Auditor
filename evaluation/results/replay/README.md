# Saved replay results

The four development cases ran on 23 December 2026, with three attempts per step.

Each folder holds 9 runs and 1 finding. `wrapped.diff` is the one test line the tool changed. Plotroom has none, because its plugin changes the response instead. The raw logs are left out, because they are output from other projects.

These cases were chosen by hand. Do not count them in accuracy results.

To turn them into one page:

    uv run auditor report evaluation/results/replay --out report.html
