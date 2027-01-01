# Protocol: the ordering test

**Question:** does a scored ordering let a person find every real bug after reading fewer cases?

**Status:** run once, on 25 December 2026. **The new ordering was not shown to be better** ([result](../evaluation/results/detection-2.md), [notes](../evaluation/results/detection-2-notes.md)). Its held-out cases are used up.

This page states the protocol in condensed form. The measure and pass mark were fixed before any label existed.

## Finding projects

- Public GitHub code was searched by **API version**, never by a tested field name, so that plain text search got no head start.
- Forks, archived repositories, projects without Python and projects used earlier were left out. One project per owner was kept.
- Projects were taken in a repeatable shuffled order (SHA-256 of a fixed seed and the name) and pinned to a commit.

## Cases

A **case** is one project and one field. Two fields: `merge_commit_sha`, a rare word, and `assignee`, a common one.

A project is a case for a field if the word appears both in a test-like Python or JSON file and in a Python file that is not test-like. The first cases of each field were for practice (10 in all) and the next for the final test (30 in all).

## Labels

Labels come from reading code. Nothing runs.

| Label | Meaning |
|---|---|
| Confirmed | All three hold for one request: it asks for the new version; the app reads the field from its response, and a missing value would crash or change behaviour; a test fakes that response with the field |
| Lead | None is false, but at least one cannot be settled by reading |
| Harmless | At least one is false |

Rules for hard cases:

1. All three parts must concern the same request and the code handling its response.
2. A version header on another request proves nothing.
3. A library's default version counts only if the library's published code shows it is sent.
4. Only the exact field counts: reading `assignees` is not reading `assignee`.
5. "Changes behaviour" includes a crash, a different result, a skipped safety check and a slower fallback.
6. A fake counts even if it enters below the network layer.
7. If a part cannot be settled, the case is a lead. One clearly false part makes it harmless.
8. "Confirmed" means confirmed by reading. It is not proof of a hidden failure.

Labels were final before any method ran on the cases. They are kept outside the repository; only their SHA-256 is published, and project names are withheld.

## Measure and pass mark

**Main number:** cases a person reads before every confirmed bug is found. Lower is better. Leads are left out. Ties are averaged over every possible order.

**To pass:** at least 20% lower than plain search **and** lower than the existing detector. With fewer than 5 confirmed cases the result is "too small to tell".

The ordering was frozen by commit and file digest before the run ([script](../evaluation/score_sorting.py)).

## Deviations

- After the protocol was fixed, but before any test label, the screening was limited to cases whose code is in Python, the only language the detector reads.
- The reading rules above were added before any test label. They did not change the meaning of the labels.
- After checking the labels alone, the author showed them to an AI reviewer for a second look. This was after the methods were frozen. The protocol had not allowed it.
- The first attempt stopped while unpacking an archive, before any method ran. The script was changed to skip a link pointing outside a project.

An AI assistant drafted the labels, and the author checked all confirmed cases and a sample of harmless ones by hand.

## Limits

30 cases is a small sample, about two fields of one API in Python. The main number depends on the last bug found, so one case can move it a lot. Code search covers default branches only, and some searches could not be read to the end.
