# Saved audit results

The [saved audits](../../audits/README.md) ran on 23 December 2026 for croft and Plotroom and on 24 December 2026 for java-dependency-analyzer and ogayn. Each step ran three times.

Each folder holds 9 runs and 1 finding. `wrapped.diff` is the one test line the tool changed, where the fake answer is a dictionary. croft-fixed has no folder, because nothing was found to replay. The raw logs are left out, because they are output from other projects.

These cases were chosen by hand. Do not count them in accuracy results. The expected and actual answers are in [evaluation/audits](../../audits/README.md#actual-answers).
