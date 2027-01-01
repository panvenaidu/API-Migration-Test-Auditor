# Explanations: fixed text against AI

**Question:** can one free AI model on the owner's computer explain a result better than a fixed template, without saying anything the evidence does not show?

The verdict is not part of the question. It is copied from the saved result, and neither the template nor the model can change it.

**Answer, 24 December 2026:** yes, for one of the four questions. The AI text passed all four marks on the 5 test cases. Claude counted first, then the owner checked the 10 AI sentences against the code: all right. See [Test](#test).

## The rules

Written on 24 December 2026, before any AI text existed. The numbers below do not change after this.

**Same evidence for both.** Each explanation gets the change note, the app line that reads the field, the fake answer, the test and what the runs did. The note is looked up through the rule, not searched for, because the exact change is known. Later fixes of a project are never shown.

**Same four questions for both.**

1. What changed in the API?
2. What does the app do with the field?
3. What did the replay show?
4. What could a person do next? This is always labelled as a suggestion.

**Every sentence names its evidence.** An automatic check then refuses a text that cites evidence that does not exist, names something its evidence does not contain, or claims more than the verdict. A refused AI text is replaced by the template, and counts as the template's text.

**Cases**

| Set | Cases | Used for |
|---|---|---|
| Practice | Plotroom, 4 results: broken and fixed version, 2 tests each. More app lines from round 2 on | Improving the template, the prompt and the check |
| Test | arsi, bolens, croft, java-dependency-analyzer, ogayn, 1 result each | One run, after everything is frozen |

croft has two saved results for the same test. Only the newer one counts.

**What is counted, by hand, for every sentence**

- **Supported:** everything the sentence says follows from the evidence it was given.
- **Unsupported:** it adds something the evidence does not show.
- **Wrong:** it contradicts the evidence or the verdict, or calls something a bug. This is worse than unsupported and is counted apart.
- **Citation fits:** the evidence it names is enough to support it.
- **Points covered:** one per question, so 4 per case and 20 in all. What a full answer to each question must say is written in `points.json` after the prompt is frozen and before the test runs.

**Pass mark.** The AI text is used in the report only if, on the 5 test cases, all four are true:

1. No sentence is wrong.
2. At most 1 sentence is unsupported.
3. At least 9 of 10 citations fit.
4. It covers at least 3 more points than the template.

If one is missed, the template is used, the result is reported as it is, and the test is not run again.

**Known limits, before the run**

- 5 cases are few. This can show a clear failure, not a small advantage.
- Claude writes the template, the prompt and the points, and counts first. The owner checks the counts, and the owner's answer wins.
- Claude had already seen the code of some test cases in earlier work. The model had not.
- No test case has the verdict "inconclusive". Only practice cases do.

## Practice

Three practice sets used `qwen3.5:9b`. An AI assistant scored them without independent human verification.

| Saved output | Scope | Result |
|---|---|---|
| [Full explanations](practice-model-round-1.json) | 4 cases | 1 wrong and 3 unsupported sentences out of 23 |
| [Code use in JSON](practice-model-round-2.json) | 12 lines of code | 3 incomplete or malformed answers |
| [Code use in plain text](practice-model-round-3.json) | The same 12 lines | 25 complete sentences, including 1 missing a condition |

The final evaluation used fixed text for the API change, result and next step. The model saw only the code that used the field. The first three criteria below apply to its sentences alone. The fourth compares the combined explanation with the template. The settings and prompt were fixed before testing.

## Test

The test ran once on 24 December 2026. [Model answers](test-model.json) and [template answers](test-template.json) are preserved as generated. The automatic check accepted all model answers. These files predate automatic recording of the source revision.

| | Pass mark | Result | |
|---|---|---|---|
| 1. Wrong sentences | 0 | 0 of 10 | Pass |
| 2. Unsupported sentences | at most 1 | 0 of 10 | Pass |
| 3. Citations that fit | at least 9 of 10 | 10 of 10 | Pass |
| 4. Points covered | at least 3 more than the template | 19 of 20, against 15 of 20 | Pass: 4 more |

**Who counted:** Claude counted all four. On 24 December 2026 the owner read the 10 AI sentences next to the code and found none wrong. The owner knew Claude's count before, so this was not a blind check. The points covered (mark 4) are Claude's count only.

| Case | What the code does (`points.json`) | Does the AI text say it? |
|---|---|---|
| arsi | Compares the value with two others, as one condition for an outer merge | Yes |
| bolens | Compares the value with the analysed commit, and returns None if they differ | **No.** It names the comparison, but not what it decides |
| croft-broken | Skips the pull request if the value is not among the shipped commits | Yes |
| java-dependency-analyzer | Uses the old score only if nothing newer is there | Yes |
| ogayn | Copies the value into a record in the payload | Yes |

The template covers "change", "result" and "next" in all 5 cases, and "use" in none, because a quoted line of code does not count as an explanation.

**What this does and does not show**

- On 5 cases, this model describes a short piece of Python correctly. That is a small sample, and it says nothing about other models or longer code.
- The gain is only in "use". When the model wrote all four answers in practice, it made mistakes in "result" and "next". That is why the fixed text keeps those.
- Points 2 and 3 of the pass mark measure nearly the same thing now, because the model sees only one piece of evidence.
- The template could not win on "use" by its design. The real question was whether the AI could add it without mistakes.
- The model sees one function. If the value matters somewhere else, it cannot know.
- The automatic check cannot see a false sentence that uses only real names. A test shows this limit.
