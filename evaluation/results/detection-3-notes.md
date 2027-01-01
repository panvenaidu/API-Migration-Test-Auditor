# Notes on the third detection test

[`detection-3.md`](detection-3.md) is the script's own report, unchanged (sha256 `e1e70704c2379538a13124b6a008414ee4246981ad58fc6cb714791fe0277032`). The owner ran the test on their Mac and sent what the script printed. The script's own layout, filled with these counts, gives the same text byte for byte. This page adds, by hand, what the script could not know. The section "What the numbers mean" was written after the run. The rest was prepared before it, and only the places that name the result were filled in.

**In one line:** too small to tell. 0 of 3 confirmed cases and 8 of 27 harmless cases moved down. The check stays, marked as unproven.

## What the numbers mean

- **Too few confirmed cases.** The rules want at least 5, and there were 3. So "no confirmed case moved down" says very little: with 3 cases, that can be luck.
- **The other mark was not reached either.** At least 1 in 3 harmless cases had to move down. That is 9 of 27, and there were 8. The frozen rules look at the number of cases first, so the result is "too small to tell" and not "not passed". Nobody may read it as "almost passed".
- **`assignee`:** no case was confirmed, and only 1 of 10 harmless ones moved down. So this test gives no sign that the check helps with this common word.
- **The 3 confirmed cases are all about `merge_commit_sha`,** like every bug that we know.

## This was not a fully blind test

The rules say that no other AI sees the labels before the test. That was not kept.

- **Another AI saw label material before the run.** The owner had checked the labels alone first. It is not known when exactly that AI looked, or whether it saw all labels or a part.
- **One label was changed before the run.** The owner had flagged it, and confirmed the change after that look. We do not say which one or how, because that could name a project.
- **An AI drafted all labels** and did both second checks itself. So the owner's own check was the only independent one.
- **A second reviewer AI** saw some talk about the labels, after its review of the test's script.
- **What still protects the result:** the detector, the rules and the pass mark were frozen on 25 December, before the first project was read, and the script compares them. Nobody could fit the detector to a label.

## One new rule and one clarification came after the freeze

Both are in the [rules](../../docs/detection-test-3.md), with their times. Neither changed a label or the pass mark.

**The clarification** says what happens to an archive that cannot be unpacked safely, and how 500 MB is counted. The search worked this way from its first download, but the text was written while projects were already being collected. No case changed because of it.

**The new rule** is about projects that are gone. The search met projects that are no longer on GitHub, and the frozen rules did not say what to do.

- They are skipped and counted apart. The first skip was on 25 December at 20:56:01 UTC. The owner's yes came at 21:28:40 UTC, so after it.
- **It can shift the sample a little.** Projects that disappear may differ from those that stay. 6 of 975 projects were gone.

## The counts of the search

| Projects | Number |
|---|---|
| Taken from the saved list, from number 525 on | 975 |
| Over 500 MB | 55 |
| Could not be unpacked: a file name too long for macOS | 1 |
| Could not be unpacked for safety | 0 |
| Gone from GitHub | 6 |
| Read | 913 |
| Read, and without an alert | 883 |

The 30 cases come from 29 projects: 20 for `merge_commit_sha`, 10 for `assignee`. 913 minus 883 is 30 projects with an alert. The one without a case probably had alerts only for a field that was already full ([rules](../../docs/detection-test-3.md), section 2).

## How to read the table

- **"Confirmed, of all cases" leaves out the leads.** It means "of the confirmed and harmless cases". The rules count leads apart, so the number is right. There were no leads, so here it is the same.
- **"Confirmed" means confirmed by reading the code.** Nothing ran. It is not proof of a hidden failure.
- **A case that moved down is still shown.** The group "less likely" comes last, and no alarm is removed.

## What this test cannot say

- **How many bugs the detector misses.** The cases are only projects where it alerts, so there is no recall.
- **How it does on all of GitHub.** The list came from searches for the API version, and 2 of the 10 were not read to the end.
- **Much more than 30 cases can say.** One confirmed case that moved down would have changed the answer to "not passed".
- **Anything about code that is joined without an import,** such as one script that starts another. A real bug there would be pushed down.

The 30 cases are used up. Nobody tunes on them, and the test must not run again.
