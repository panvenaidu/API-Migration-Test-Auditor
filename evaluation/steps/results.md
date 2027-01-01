# What each step leaves for a person: the counts

Written by `compare.py`, under the rules in [README.md](README.md). Known projects, picked by hand. **Not an accuracy score.**

Edited by hand on 1 January 2027: the tables and totals count public projects only.

| Way | Affected projects kept | Not affected, but still open | Left for a person |
|---|---|---|---|
| 1. Plain search | 4 of 4 | 2 of 2 | 19 files |
| 2. Detector | 4 of 4 | 2 of 2 | 27 candidates |
| 3. Detector and replay | 4 of 4 | 1 of 2 | 24 tests or candidates |

## Each project

| Project | Affected? | Search: files to open (lines) | Detector: candidates | Replayed tests | Not replayed | Left for a person after the replay |
|---|---|---|---|---|---|---|
| croft | Yes | 1 (1) | 1 | 1 failure shown | 0 | 1 |
| Plotroom | Yes | 13 (36) | 15 | 1 failure shown, 1 no problem seen | 13 | 14 |
| bolens/.github | Yes | 1 (2) | 1 | 1 failure shown | 0 | 1 |
| ARSI | Yes | 1 (2) | 2 | 1 failure shown | 1 | 2 |
| java-dependency-analyzer | No | 2 (8) | 7 | 1 no problem seen | 6 | 6 |
| OGAYN | No | 1 (1) | 1 | 1 no problem seen | 0 | 0 |

## The fixed versions, counted apart

| Project | Affected? | Search: files to open (lines) | Detector: candidates | Replayed tests | Not replayed | Left for a person after the replay |
|---|---|---|---|---|---|---|
| croft, fixed | Fixed | 1 (1) | 0 | nothing to replay | 0 | 0 |
| Plotroom, fixed | Fixed | 14 (41) | 15 | 2 inconclusive | 13 | 15 |

## Machine time in seconds

Reading, search and detector: the middle of 3 tries on one computer. No time here is a person's time.

| Project | Read the files | Plain search | Detector |
|---|---|---|---|
| croft | 0.20 | 0.002 | 0.001 |
| Plotroom | 4.24 | 0.063 | 0.101 |
| bolens/.github | 0.11 | 0.001 | 0.002 |
| ARSI | 0.09 | 0.000 | 0.002 |
| java-dependency-analyzer | 0.18 | 0.005 | 0.003 |
| OGAYN | 3.56 | 0.022 | 0.139 |
| croft, fixed | 0.14 | 0.002 | 0.001 |
| Plotroom, fixed | 5.10 | 0.063 | 0.096 |

## Replay time in seconds

Added up from the saved records of GitHub's computer. Each run counts from the start of its container until it is gone. Not in these numbers, because no record holds them: downloading, installing packages, and the check of the container before each step.

| Project | Each replayed test: its 9 runs together | All replayed tests of the project |
|---|---|---|
| croft | 12.72 | 12.72 |
| Plotroom | 44.89 and 35.95 | 80.84 |
| bolens/.github | 12.42 | 12.42 |
| ARSI | 12.82 | 12.82 |
| java-dependency-analyzer | 18.02 | 18.02 |
| OGAYN | 16.35 | 16.35 |
| Plotroom, fixed | 54.81 and 46.87 | 101.68 |

The shortest test took 12.42 seconds, the longest 54.81.
