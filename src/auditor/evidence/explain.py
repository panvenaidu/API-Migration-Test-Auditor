"""Explain one saved result in four short parts, each sentence with its evidence.

1. gather    collects the evidence: the change note, the code lines and the runs. Nothing is
             searched. The rule leads to its note and the candidate names its lines.
2. template  writes the explanation from fixed sentences.
3. problems  checks any explanation and lists what its evidence does not back up.

A local AI model may add to the answer about the app's code (local_model.py). It must pass the
same check. Nothing here can change a verdict: the verdict goes in, and only text comes out.
"""

import ast
import re
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Annotated, Literal
from urllib.parse import quote, unquote

from pydantic import Field

from auditor.apifiles.compare import field_name, named_in, same
from auditor.evidence.notes import Corpus, Note
from auditor.records import Candidate, Finding, Model, Rule, Run, Text, Url
from auditor.reports.load import RAN, CaseResult, Line
from auditor.reports.removal import corrected, in_every_run, not_removed

Part = Literal["change", "use", "result", "next"]
QUESTIONS: dict[Part, str] = {
    "change": "What changed in the API?",
    "use": "What does the app do with the field?",
    "result": "What did the replay show?",
    "next": "Suggestion: what could a person do next?",
}

Read = Callable[[str], str]
"""Gives the text of one project file at the candidate's commit."""


class Item(Model):
    """One piece of evidence. An explanation may say only what its items show."""

    key: Text
    label: Text
    text: Text
    line: str | None = None
    """The exact line, when the item is a piece of code."""
    url: Url | None = None
    """Where to check it. The runs and limits have none: they stand in the report itself."""


class Sentence(Model):
    part: Part
    text: Text
    cites: Annotated[list[Text], Field(min_length=1)]


# Step 1. Gather the evidence.


def the_field(rule: Rule) -> str:
    names = {field_name(match.field_path) for match in rule.matches}
    if len(names) != 1:
        raise ValueError(f"{rule.id}: expected one field, found {', '.join(sorted(names))}")
    return names.pop()


def note_for(rule: Rule, corpus: Corpus) -> Note:
    """The note behind a rule: it names the field and shares an endpoint with the rule."""
    if rule.citation.source_sha256 != corpus.source_sha256:
        raise ValueError(f"{rule.id}: the saved notes come from another text than the rule")
    places = {same(f"{match.method} {match.route}") for match in rule.matches}
    found = [
        note
        for note in corpus.notes
        if the_field(rule) in named_in(note) and places & {same(e) for e in note.endpoints}
    ]
    if len(found) != 1:
        raise ValueError(f"{rule.id}: expected one note about it, found {len(found)}")
    return found[0]


def function_at(source: str, line: int) -> tuple[int, int] | None:
    """First and last line of the smallest function around a line, or None outside of any."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    around = [
        (node.lineno, node.end_lineno or node.lineno)
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and min([node.lineno, *(d.lineno for d in node.decorator_list)]) <= line
        and line <= (node.end_lineno or node.lineno)
    ]
    return min(around, key=lambda span: span[1] - span[0], default=None)


def code_lines(source: str) -> list[str]:
    """The lines as Python and GitHub count them. splitlines() also ends a line at a form feed and
    a few other characters, and then every later line would have a wrong number."""
    return source.removesuffix("\n").split("\n")


def excerpt(source: str, line: int, around: int) -> str:
    """The lines around one line, cut where its function starts and ends."""
    lines = code_lines(source)
    if not 1 <= line <= len(lines):
        raise ValueError(f"line {line} is not in the file")
    first, last = function_at(source, line) or (1, len(lines))
    first, last = max(first, line - around), min(last, line + around)
    return "\n".join(lines[first - 1 : last])


def place_of_test(finding: Finding, candidate: Candidate) -> tuple[str, int] | None:
    """Where the test that ran is written: from the audit, or from an older candidate."""
    for item in finding.evidence:
        if item.claim.startswith(RAN):
            path, _, line = item.url.partition(f"/{candidate.commit}/")[2].partition("#L")
            return unquote(path), int(line)
    return next(((s.path, s.line) for s in candidate.locations if s.role == "test"), None)


def seen(runs: list[Run], arm: str) -> str:
    """What happened in one step, in words and counts, such as "passed 3 of 3 times"."""
    own = [run for run in runs if run.arm == arm]
    counted = Counter(run.outcome for run in own)
    return " and ".join(f"{name} {n} of {len(own)} times" for name, n in counted.items())


def reasons(runs: list[Run], arm: str) -> list[str]:
    return list(dict.fromkeys(run.detail for run in runs if run.arm == arm and run.detail))


AROUND = {"version": 1, "app": 30, "fake": 6, "test": 40}
"""How many lines to read before and after each code line."""


def code_places(case: CaseResult) -> dict[str, tuple[str, str, int]]:
    """Label, file and line of each code line that a record names. Others are simply not there."""
    spots = {s.role: (s.path, s.line) for s in reversed(case.candidate.locations)}
    wanted = {
        "version": ("App line that asks for the API version", spots.get("version_header")),
        "app": ("App line that reads the field", spots.get("field_read")),
        "fake": ("Fake answer that the test uses", spots.get("mock")),
        "test": ("The test that ran", place_of_test(case.finding, case.candidate)),
    }
    return {key: (label, *spot) for key, (label, spot) in wanted.items() if spot}


def sources(case: CaseResult, corpus: Corpus) -> dict[str, tuple[str, str | None]]:
    """What the report shows for each piece of evidence, as (text, address). Needs no code."""
    rule, candidate = case.rule, case.candidate
    number = note_for(rule, corpus).number
    note = f"GitHub's change note {number}, for API version {rule.api_version}"
    shown: dict[str, tuple[str, str | None]] = {"note": (note, rule.citation.url)}
    for key, (label, path, line) in code_places(case).items():
        place = f"{candidate.commit}/{quote(path)}#L{line}"
        url = f"{candidate.repository.rstrip('/')}/blob/{place}"
        shown[key] = (f"{label}: {path}, line {line}", url)
    return {**shown, "runs": ("What the replay did", None), "limits": ("Limits", None)}


def gather(case: CaseResult, corpus: Corpus, read: Read) -> list[Item]:
    """Everything an explanation may use."""
    finding, rule, runs = case.finding, case.rule, case.runs
    shown = sources(case, corpus)

    def item(key: str, text: str, line: str | None = None) -> Item:
        label, url = shown[key]
        return Item(key=key, label=label, text=text, line=line, url=url)

    note = note_for(rule, corpus)
    items = [item("note", "\n".join(filter(None, [note.title, note.body])))]
    for key, (_, path, line) in code_places(case).items():
        source = read(path)
        text = excerpt(source, line, AROUND[key])
        items.append(item(key, text, code_lines(source)[line - 1].strip()))
    missed = not_removed(runs)
    field, last = the_field(rule), seen(runs, "change")
    third = f"with only {field} removed: {last}"
    if missed:
        third = f"which takes out only {field}: {last or 'never ran'}"
    told = [
        f"1. The test as written: {seen(runs, 'original')}.",
        f"2. Through our tool, with nothing removed: {seen(runs, 'control')}.",
        f"3. Through our tool, {third}.",
        *([missed] if missed else []),
        *(f"Reason recorded in step 3: {reason}" for reason in reasons(runs, "change")),
    ]
    limits = "\n".join(corrected(finding.limits, runs))
    return [*items, item("runs", "\n".join(told)), item("limits", limits)]


# Step 2. The fixed text.


def template(case: CaseResult, items: list[Item]) -> list[Sentence]:
    """The explanation in fixed sentences. It says only what a lookup can know."""
    field = the_field(case.rule)
    known = {item.key: item for item in items}
    told: list[Sentence] = []

    def say(part: Part, text: str, *cites: str) -> None:
        told.append(Sentence(part=part, text=text, cites=[c for c in cites if c in known]))

    version = case.rule.api_version
    say(
        "change",
        f"From version {version}, GitHub's answers no longer have `{field}` in the places that "
        "our rule lists. Other answers may still have it.",
        "note",
    )
    if app := known.get("app"):
        place = app.label.partition(": ")[2]
        say("use", f"The app reads it in {place}: `{app.line}`.", "app")
    else:
        say("use", "No record names the line where the app reads it.", "limits")

    with_it, without = seen(case.runs, "control"), seen(case.runs, "change")
    first = "with the field" if in_every_run(case.runs, "control") else "with nothing taken out"
    missed = not_removed(case.runs)
    if missed is None:
        say("result", f"The test {with_it} {first}, and {without} without it.", "runs")
    else:
        # Never say "without it" about a run that may still have had the field.
        third = f", and {without} in the step that takes the field out" if without else ""
        say("result", f"The test {with_it} {first}{third}.", "runs")
        say("result", missed, "runs")
    where = "without it" if missed is None else "in that step"
    for reason in reasons(case.runs, "change"):
        say("result", f"What was recorded {where}: “{reason}”.", "runs")
    match case.finding.observation:
        case "replay_failed":
            say(
                "result",
                "So it passes today only because its fake answer still has the field.",
                "fake",
                "runs",
            )
            if app:
                say(
                    "next", "Check what the app does at that line when the field is missing.", "app"
                )
            else:
                find = "Find where the app reads the field, and check what it does without it."
                say("next", find, "limits", "fake")
        case "no_regression_observed":
            say(
                "result",
                "So this one test does not need the field. It says nothing about other tests.",
                "runs",
            )
            if "fake" in known:
                say("next", "Take the field out of the fake answer, as in the new version.", "fake")
            else:
                find = "Find the test's fake answer, and take the field out, as in the new version."
                say("next", find, "limits")
        case _:
            say("result", "The runs give no clear answer, so they show nothing.", "runs")
            for limit in corrected(case.finding.limits, case.runs):
                if limit.startswith("The field was found"):
                    say("result", limit, "limits")
            if "test" in known or "fake" in known:
                by_hand = "Read the test and its fake answer, and decide by hand."
                say("next", by_hand, "test", "fake")
            else:
                say("next", "Find the test and its fake answer, and decide by hand.", "limits")
    body = known["note"].text.partition("\n")[2]
    if body:
        say("next", f"GitHub's note says: “{body}”", "note")
    return told


# Step 3. The automatic check.

QUOTE = re.compile(r"“[^”]*”")
CODE = re.compile(r"`([^`]+)`")
NAME = re.compile(r"\b[A-Za-z]\w*_\w+\b")
NUMBER = re.compile(r"\d+(?:[.,-]\d+)*")
TOO_MUCH = re.compile(
    r"\b(bugs?|safe|safely|proves?|proven|guarantees?|guaranteed|confirms?|confirmed)\b",
    re.IGNORECASE,
)
"""Words that claim more than a replay can show. Only a person's review may confirm a bug."""
GUESS = re.compile(
    r"\b(likely|probably|possibly|perhaps|maybe|presumably|seems?|appears? to)\b", re.IGNORECASE
)
"""Words that announce a guess. An explanation says what the evidence shows, or nothing."""


def flat(text: str) -> str:
    return " ".join(text.split())


def problems(sentences: list[Sentence], items: list[Item]) -> list[str]:
    """What is wrong with an explanation, or an empty list.

    It catches made-up evidence, names, numbers and quotes, broken sentences, open guesses, and
    claims that go too far. It cannot tell whether a sentence is true.
    """
    known = {item.key: flat(f"{item.label}\n{item.text}") for item in items}
    found = [
        f"no answer to: {question}"
        for part, question in QUESTIONS.items()
        if not any(sentence.part == part for sentence in sentences)
    ]
    for sentence in sentences:
        text = sentence.text
        if strange := [key for key in sentence.cites if key not in known]:
            found.append(f"no such evidence: {', '.join(strange)}")
            continue
        shown = " ".join(known[key] for key in sentence.cites)
        parts = {*CODE.findall(text), *(quoted[1:-1] for quoted in QUOTE.findall(text))}
        own = QUOTE.sub(" ", text)
        parts |= {*NAME.findall(own), *NUMBER.findall(own)}
        # `sha()` is a usual way to write that sha is a function.
        found += [
            f"not in its evidence: {name}"
            for name in sorted(parts)
            if flat(name).removesuffix("()") not in shown
        ]
        if text[-1] not in ".”" or text.count("`") % 2:
            found.append(f"not a finished sentence: {text}")
        # A quote shows what someone else wrote, so it is not our claim.
        found += [f"claims too much: {word}" for word in TOO_MUCH.findall(own)]
        found += [f"guesses: {word}" for word in GUESS.findall(own)]
    return found


def lines(
    sentences: list[Sentence],
    items: list[Item],
    written: Sequence[Sentence] = (),
    model: str | None = None,
) -> tuple[Line, ...]:
    """The explanation as the report shows it. written: the sentences that the model wrote."""
    known = {item.key: (item.label, item.url) for item in items}
    return tuple(
        Line(
            QUESTIONS[sentence.part],
            sentence.text,
            tuple(known[key] for key in sentence.cites),
            model if sentence in written else None,
        )
        for sentence in sentences
    )
