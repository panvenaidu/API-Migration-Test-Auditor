"""Check the explanations. No model and no internet: the model's answers here are made up."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from auditor.evidence import local_model
from auditor.evidence.explain import (
    QUESTIONS,
    Sentence,
    excerpt,
    gather,
    lines,
    note_for,
    problems,
    template,
)
from auditor.evidence.notes import saved_notes
from auditor.records import load_record
from auditor.reports.load import load
from auditor.reports.page import render

ROOT = Path(__file__).parents[1]
RULES = ROOT / "rules/github"
AUDITS = ROOT / "evaluation"
APP = "def ship(pull):\n    sha = pull['merge_commit_sha']\n    return sha in SHIPPED\n"


@pytest.fixture
def case():
    """The saved croft result. Its code is replaced by made-up lines, so nothing is downloaded."""
    (found,) = load(
        AUDITS / "results/audit/croft-broken", AUDITS / "audits/croft-broken/candidates", RULES
    )
    return found


def read(_path):
    return "\n" * 180 + APP * 60


@pytest.fixture
def items(case):
    return gather(case, saved_notes(), read)


def seen_as(case, observation):
    return replace(case, finding=case.finding.model_copy(update={"observation": observation}))


@pytest.mark.parametrize("file", sorted(RULES.glob("*.json")), ids=lambda file: file.stem)
def test_every_rule_in_use_leads_to_exactly_one_note(file):
    rule = load_record(file.read_bytes())
    numbers = {"rate": 1, "cvss": 19, "merge_commit_sha": 22, "assignee": 24}
    field = rule.matches[0].field_path.split(".")[-1]
    assert note_for(rule, saved_notes()).number == numbers[field]


def test_a_rule_from_another_text_is_refused(case):
    other = saved_notes().model_copy(update={"source_sha256": "0" * 64})
    with pytest.raises(ValueError, match="another text"):
        note_for(case.rule, other)


def test_the_evidence_holds_the_note_the_code_and_the_runs(items):
    known = {item.key: item for item in items}
    assert list(known) == ["note", "version", "app", "fake", "test", "runs", "limits"]
    assert known["app"].url.endswith("/scripts/release_now.py#L201")
    assert known["test"].url.endswith("/scripts/tests/test_release_now.py#L328")
    assert "only merge_commit_sha removed: failed 3 of 3 times" in known["runs"].text


def test_code_is_cut_at_the_function_around_the_line():
    source = "x = 1\n" + APP + "y = 2\n"
    assert excerpt(source, 3, 10) == APP.rstrip()
    assert excerpt(source, 3, 0) == "    sha = pull['merge_commit_sha']"
    assert excerpt("not python (\nb\nc", 2, 1) == "not python (\nb\nc"
    with pytest.raises(ValueError, match="line 9"):
        excerpt(source, 9, 1)


@pytest.mark.parametrize("mark", ["\f\n", "x = '\u2028'\n", "\x1c\n"])
def test_lines_are_counted_as_python_and_github_count_them(mark):
    """Python's splitlines() also ends a line at these, and then the report quoted another line."""
    source = mark + "\n" + APP + "y = 2\n"
    line = next(n for n, text in enumerate(source.split("\n"), 1) if "merge_commit_sha" in text)
    assert excerpt(source, line, 0) == "    sha = pull['merge_commit_sha']"


@pytest.mark.parametrize("observation", ["replay_failed", "no_regression_observed", "inconclusive"])
def test_the_template_answers_every_question_and_passes_the_check(case, items, observation):
    told = template(seen_as(case, observation), items)
    assert list(dict.fromkeys(s.part for s in told)) == list(QUESTIONS)
    assert problems(told, items) == []


def counted(case, control, change):
    """The same result, with other numbers of times that the field was found."""
    left = {"control": list(control), "change": list(change)}
    runs = [
        run.model_copy(update={"match_count": left[run.arm].pop(0)}) if run.arm in left else run
        for run in case.runs
    ]
    return replace(seen_as(case, "inconclusive"), runs=runs)


NOTHING = "The field was never found in that step, so nothing was taken out."


@pytest.mark.parametrize(
    ("control", "change", "said"),
    [
        ([0, 0, 0], [0, 0, 0], NOTHING),
        ([1, 1, 1], [0, 0, 0], NOTHING),
        ([1, 1, 1], [1, 0, 1], "The field was taken out in only 2 of 3 runs."),
        ([1, 1, 1], [1, None, 1], "Not every run finished, so nobody knows"),
        ([0, 0, 0], [2, 2, 2], None),
        ([1, 1, 1], [2, 2, 2], None),
    ],
)
def test_the_text_says_that_a_field_was_removed_only_if_it_was(case, control, change, said):
    case = counted(case, control, change)
    items = gather(case, saved_notes(), read)
    told = template(case, items)
    assert problems(told, items) == []
    result = " ".join(sentence.text for sentence in told if sentence.part == "result")
    runs = next(item.text for item in items if item.key == "runs")
    assert ("without it" in result) == (said is None)
    assert ("only merge_commit_sha removed" in runs) == (said is None)
    assert ("with the field" in result) == (0 not in control)
    assert (said or "The test") in result
    assert (said or "The test") in runs


def third_step(page):
    """The report's row about the step that takes the field out."""
    return next(row for row in page.split("<tr>") if "3. Field removal" in row)


@pytest.mark.parametrize(
    ("change", "said", "found"),
    [
        ([0, 0, 0], NOTHING, "0 per run"),
        ([1, 0, 1], "The field was taken out in only 2 of 3 runs.", "0 or 1 per run"),
        ([1, None, 1], "Not every run finished", "1 per run, not known for 1 of 3 runs"),
        ([None, None, None], "Not every run finished", "Not counted"),
        ([], "The step that takes the field out never ran.", "Not counted"),
        ([1, 1, 1], "with only the removed field taken out.", "1 per run"),
    ],
)
def test_the_report_says_that_a_field_was_taken_out_only_if_it_was(case, change, said, found):
    if change:
        case = counted(case, [1, 1, 1], change)
    else:
        case = replace(case, runs=[run for run in case.runs if run.arm != "change"])
    row = third_step(render([case]))
    assert said in row
    assert f"<div>{found}</div>" in row
    assert ("only the removed field taken out" in row) == (change == [1, 1, 1])


OLD_LIMITS = [
    (
        "The field was found 1 times in the control step and 0 times in the step that takes it out. "
        "Every attempt gave the same numbers, so the app does something different when the field is "
        "gone. This test does not check whether that matters."
    ),
    (
        "The field was found 1 times in the control step and 0 times in the step without it. The app "
        "behaved differently, so the two steps cannot be compared fairly."
    ),
]


@pytest.mark.parametrize("old", OLD_LIMITS)
@pytest.mark.parametrize(
    ("control", "change", "wrong"),
    [([1, 1, 1], [0, 0, 0], True), ([0, 0, 0], [1, 1, 1], True), ([1, 1, 1], [2, 2, 2], False)],
)
def test_an_old_limit_that_blames_the_missing_field_gets_a_correction(
    case, old, control, change, wrong
):
    case = counted(case, control, change)
    case = replace(case, finding=case.finding.model_copy(update={"limits": [old, "Another."]}))
    items = gather(case, saved_notes(), read)
    told = template(case, items)
    assert problems(told, items) == []
    for shown in (render([case]), items[-1].text, " ".join(line.text for line in told)):
        assert old in shown
        assert ("Correction: the field was not found in every run" in shown) == wrong
    assert case.finding.limits == [old, "Another."]


@pytest.mark.parametrize("file", sorted(RULES.glob("*.json")), ids=lambda file: file.stem)
def test_the_text_never_says_that_every_answer_lost_the_field(case, items, file):
    """GitHub still sends assignee, for example, in answers that the rule does not list."""
    rule = load_record(file.read_bytes())
    told = template(replace(case, rule=rule), items)
    assert "in the places that our rule lists. Other answers may still have it." in told[0].text


def test_the_evidence_of_the_saved_explanations_stays_the_same(items):
    """website/pin.py builds it again and compares its digest."""
    runs = next(item.text for item in items if item.key == "runs")
    assert runs.splitlines()[:3] == [
        "1. The test as written: passed 3 of 3 times.",
        "2. Through our tool, with nothing removed: passed 3 of 3 times.",
        "3. Through our tool, with only merge_commit_sha removed: failed 3 of 3 times.",
    ]


@pytest.mark.parametrize("observation", ["replay_failed", "no_regression_observed", "inconclusive"])
@pytest.mark.parametrize(
    "missing",
    [{"app"}, {"fake"}, {"test", "fake"}, {"version", "app", "fake", "test"}],
    ids=lambda keys: "-".join(sorted(keys)),
)
def test_a_missing_line_is_said_and_never_crashes(case, items, observation, missing):
    fewer = [item for item in items if item.key not in missing]
    told = template(seen_as(case, observation), fewer)
    assert list(dict.fromkeys(s.part for s in told)) == list(QUESTIONS)
    assert problems(told, fewer) == []
    if "app" in missing:
        assert "No record names the line" in next(s.text for s in told if s.part == "use")
        assert not any("at that line" in s.text for s in told)


def test_a_candidate_without_the_line_that_reads_the_field_is_explained(case):
    """As in examples/plotroom-483, whose candidate names only the test and its fake answer."""
    spots = [spot for spot in case.candidate.locations if spot.role in ("test", "mock")]
    bare = replace(case, candidate=case.candidate.model_copy(update={"locations": spots}))
    told = template(seen_as(bare, "replay_failed"), gather(bare, saved_notes(), read))
    advice = next(s for s in told if s.part == "next")
    assert advice.text.startswith("Find where the app reads the field")
    assert advice.cites == ["limits", "fake"]


GOOD = [Sentence(part=part, text="The field is gone.", cites=["note"]) for part in QUESTIONS]


@pytest.mark.parametrize(
    ("text", "cites", "problem"),
    [
        ("The field is gone.", ["blog"], "no such evidence: blog"),
        ("Use `new_sha` instead.", ["note"], "not in its evidence: new_sha"),
        ("Use squash_sha instead.", ["note"], "not in its evidence: squash_sha"),
        ("It failed 4 times.", ["runs"], "not in its evidence: 4"),
        ("GitHub says “use the head”.", ["note"], "not in its evidence: use the head"),
        ("The app has a bug.", ["runs"], "claims too much: bug"),
        ("It is stored under the key `", ["app"], "not a finished sentence: It is stored under"),
        ("It calls the function. ] }", ["app"], "not a finished sentence: It calls the"),
        ("The app probably stores it.", ["app"], "guesses: probably"),
        ("This proves that the app is safe.", ["runs"], "claims too much: safe"),
        # The name exists, but not in the evidence that the sentence cites.
        ("The app looks in `SHIPPED`.", ["note"], "not in its evidence: SHIPPED"),
    ],
)
def test_the_check_refuses(items, text, cites, problem):
    told = [*GOOD, Sentence(part="use", text=text, cites=cites)]
    assert any(found.startswith(problem) for found in problems(told, items))


def test_the_check_accepts_names_and_numbers_from_the_evidence(items):
    text = "The app looks for `merge_commit_sha` in `SHIPPED` with `ship()`, line 201."
    assert problems([*GOOD, Sentence(part="use", text=text, cites=["app"])], items) == []


def test_the_check_misses_a_false_sentence_without_names(items):
    """Its known limit. Only a person can see that this is wrong."""
    told = [*GOOD, Sentence(part="use", text="The app prints the field.", cites=["app"])]
    assert problems(told, items) == []


def test_an_unanswered_question_is_a_problem(items):
    assert problems(GOOD[:3], items) == ["no answer to: Suggestion: what could a person do next?"]


def answers(*sentences):
    asked = {}

    def ask(path, body):
        asked.update(body, path=path)
        return {"message": {"content": "\n\n".join(sentences) + "\n"}}

    return asked, ask


def test_the_model_sees_only_the_app_code_and_is_not_told_the_verdict(items):
    app = next(item for item in items if item.key == "app")
    asked, ask = answers("It looks for the value in `SHIPPED`.")
    (told,) = local_model.describe("merge_commit_sha", app, ask)
    assert (told.part, told.cites) == ("use", ["app"])
    assert asked["path"] == "chat"
    question = asked["messages"][1]["content"]
    assert app.text in question
    assert not any(
        item.text in question for item in items if item.key in ("note", "runs", "limits")
    )


def test_good_sentences_follow_the_fixed_one_and_change_nothing_else(case, items):
    told = template(case, items)
    app = next(item for item in items if item.key == "app")
    _, ask = answers("It looks for the value in `SHIPPED`.")
    written = local_model.describe("merge_commit_sha", app, ask)
    longer = local_model.add(told, written, items)
    assert [s for s in longer if s not in written] == told
    assert [s.part for s in longer].index("result") == [s.part for s in told].index("result") + 1


@pytest.mark.parametrize("gap", [" ", "\n", "\n\n"])
def test_each_sentence_of_the_model_is_checked_and_counted_apart(items, gap):
    app = next(item for item in items if item.key == "app")
    _, ask = answers(f"It reads `pull`. This decides, e.g. for v1.2, what ships.{gap}`ship` ends.")
    told = local_model.describe("merge_commit_sha", app, ask)
    assert [s.text for s in told] == [
        "It reads `pull`.",
        "This decides, e.g. for v1.2, what ships.",
        "`ship` ends.",
    ]


@pytest.mark.parametrize("bad", ["It likely ships.", "It calls `made_up`.", "The app is safe."])
def test_one_bad_sentence_keeps_the_fixed_text_as_it_was(case, items, bad):
    told = template(case, items)
    app = next(item for item in items if item.key == "app")
    _, ask = answers("It looks for the value in `SHIPPED`.", bad)
    written = local_model.describe("merge_commit_sha", app, ask)
    assert local_model.add(told, written, items) == told


def test_names_between_backticks_are_shown_as_code(case, items):
    told = Sentence(part="use", text="It reads `a < b` here.", cites=["app"])
    page = render([replace(case, explanation=lines([told], items))])
    assert "It reads <code>a &lt; b</code> here." in page


def test_the_report_shows_text_and_evidence_and_keeps_the_verdict(case, items):
    before = render([case])
    bad = Sentence(part="use", text="<b>The replay passed</b>", cites=["app", "runs"])
    page = render([replace(case, explanation=lines([bad], items))])
    assert "In short" in page and "In short" not in before
    assert "&lt;b&gt;The replay passed&lt;/b&gt;" in page
    assert "release_now.py#L201" in page.partition("In short")[2].partition("</dl>")[0]
    assert page.count("Failure shown</strong>") == before.count("Failure shown</strong>")


def test_the_model_and_prompt_in_use_are_the_ones_that_were_tested():
    """A new prompt or model needs a new test with new cases (evaluation/explanations)."""
    saved = json.loads((AUDITS / "explanations/test-model.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256(local_model.RULES.encode()).hexdigest()
    used = (local_model.MODEL, local_model.OPTIONS, digest)
    assert used == (saved["model"], saved["options"], saved["rules_sha256"])
