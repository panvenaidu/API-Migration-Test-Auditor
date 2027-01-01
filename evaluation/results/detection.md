# Detection results (week 3)

Scored once, on held-out projects neither method had seen. Raw counts. The unit is one
project per rule. Project names stay private, because some may be live bugs.

- Detector commit: `2969d0e0b9f75fb931d4c51ee0f7700af53df74e`. Python 3.14.4.
- Scored at commit `1fefde18c5684708a13e7af9c7f5f95830b0eb95` on 2026-12-23.
- Projects: 8 confirmed, 5 leads, 9 harmless.
- Files that could not be read, across all projects: 21.

| Measure (`merge_commit_sha` rule) | Plain search | Detector |
|---|---|---|
| Alerts, on confirmed and harmless projects | 13 | 9 |
| Precision: correct alerts | 8 of 13 | 6 of 9 |
| Recall: confirmed cases found | 8 of 8 | 6 of 8 |
| Leads flagged (reported apart, never counted as correct) | 5 of 5 | 4 of 5 |
| Alerts on confirmed cases and leads that point at the labelled fake file | 13 of 13 | 9 of 10 |

| Measure (`rate` rule, which has no real case) | Plain search | Detector |
|---|---|---|
| False alerts, across all projects | 14 of 22 | 0 of 22 |
