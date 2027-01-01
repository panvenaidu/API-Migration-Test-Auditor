"""Turn joined records into one HTML page. It copies each verdict and never works one out."""

import re
from collections import Counter
from dataclasses import replace
from html import escape
from urllib.parse import quote

from auditor.discover.detector import is_less_likely
from auditor.records import Candidate, Finding, Rule, Run
from auditor.reports.load import RAN, CaseResult, Line, ProjectSummary, Suspected
from auditor.reports.removal import corrected, not_removed

VERDICTS = {
    "replay_failed": (
        "Failure shown",
        (
            "The test passed as written, and failed once the removed field was taken out of the fake "
            "API answer. As written, it passes only because its fake answer still has the old field, "
            "so it gives no warning about this API change. This is not proof of a bug in the app."
        ),
    ),
    "no_regression_observed": (
        "No problem seen",
        (
            "The test still passed without the removed field. This covers only this one test. It does "
            "not prove that the whole app is safe."
        ),
    ),
    "inconclusive": (
        "Inconclusive",
        "The available evidence is insufficient to reach a reliable verdict.",
    ),
    "unsupported": ("Not supported", "The tool could not replay this test."),
}
NOTHING = (
    "No test was found with an outdated fake answer for these changes, so no test ran. This does "
    "not prove that the app is safe."
)
APPROVED = "Execution approved before replay."
"""All that a public page says about an approval."""
REVIEWS = {
    "confirmed_current_bug": "Confirmed: a bug today",
    "future_migration_risk": "A risk for a future upgrade",
    "test_maintenance_needed": "The test needs updating",
    "not_a_bug": "Not a bug",
    "inconclusive": "Inconclusive",
}
ARMS = {
    "original": ("1. Original", "The test, untouched."),
    "control": (
        "2. Control",
        (
            "The fake answer goes through our tool, but nothing is removed. This shows that the tool "
            "itself does not break the test."
        ),
    ),
    "change": ("3. Field removal", "The same as step 2, with only the removed field taken out."),
}
PLACES = {
    "version_header": "App line that names the API version",
    "field_read": "App line that reads a value with the field's name",
    "mock": "Fake answer that the test uses",
    "test": "The test",
}
SKIPPED = "Skipped "
"""Starts a coverage gap about one file that could not be read."""
STYLE = """
:root { color-scheme: light dark; --line: #8886; --soft: #8881; --link: light-dark(#0550ae, #79b8ff);
  --bad: light-dark(#b3261e, #ff9b93); --good: light-dark(#1a6b34, #7fd79a);
  --unsure: light-dark(#805300, #f0c060); }
body { background: Canvas; color: CanvasText; font: 16px/1.55 system-ui, sans-serif; max-width: 54rem; margin: 0 auto; padding: 1.5rem 1rem;
  overflow-wrap: break-word; }
h1, h2, h3 { line-height: 1.25; } h3 { margin: 1.6rem 0 .4rem; font-size: 1.05rem; }
a { color: var(--link); }
section { border-top: 2px solid var(--line); margin-top: 2.5rem; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; vertical-align: top; padding: .5rem .6rem; border-bottom: 1px solid var(--line); }
code, pre { font: .88em/1.45 ui-monospace, monospace; overflow-wrap: anywhere; }
pre { background: var(--soft); padding: .7rem; white-space: pre-wrap; }
.verdict { background: var(--soft); border-left: 5px solid; padding: .7rem 1rem; }
.verdict p { margin: .2rem 0; color: CanvasText; }
.bad { color: var(--bad); } .good { color: var(--good); } .unsure { color: var(--unsure); }
strong.bad, strong.good, strong.unsure { white-space: nowrap; }
dt { font-weight: 600; margin-top: .6rem; } dd { margin: .2rem 0 .2rem 1rem; }
small { opacity: .85; } .long { overflow-wrap: anywhere; } details { margin: 1rem 0; }
@media (max-width: 40rem) {
  table, tbody, tr, td { display: block; } tr:has(th) { display: none; }
  tr { border-bottom: 1px solid var(--line); padding: .6rem 0; }
  td { border: 0; padding: .2rem 0; } td::before { content: attr(data-name); font-size: .85em; opacity: .85; }
}
@media print { section { break-before: page; } }
""".strip()
TONES = {"replay_failed": "bad", "no_regression_observed": "good"}


def link(url: str, text: str) -> str:
    # Records allow only https:// addresses.
    return f'<a href="{escape(url)}">{escape(text)}</a>'


def code(text: str) -> str:
    return f"<code>{escape(text)}</code>"


def bullets(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def table(head: list[str], rows: list[list[str]]) -> str:
    top = "".join(f'<th scope="col">{escape(cell)}</th>' for cell in head)
    # On a phone each row becomes a block, and each cell shows its own column name.
    names = [escape(cell) for cell in head]
    body = "".join(
        "<tr>"
        + "".join(
            f'<td data-name="{name}"><div>{cell}</div></td>'
            for name, cell in zip(names, row, strict=True)
        )
        + "</tr>"
        for row in rows
    )
    return f"<table><tr>{top}</tr>{body}</table>"


def verdict(finding: Finding) -> str:
    title, _ = VERDICTS[finding.observation]
    return f'<strong class="{TONES.get(finding.observation, "unsure")}">{escape(title)}</strong>'


def review(finding: Finding) -> str:
    return escape(REVIEWS[finding.review.verdict]) if finding.review else "Not done yet"


def outcomes(runs: list[Run]) -> str:
    """Say what happened in words and raw counts, such as 'Passed 3 of 3'."""
    if not runs:
        return "Never ran"
    seen = Counter(run.outcome for run in runs)
    return ", ".join(f"{name.capitalize()} {n} of {len(runs)}" for name, n in seen.items())


def matches(runs: list[Run]) -> str:
    seen = sorted({run.match_count for run in runs if run.match_count is not None})
    if not seen:
        return "Not counted"
    missing = sum(run.match_count is None for run in runs)
    unknown = f", not known for {missing} of {len(runs)} runs" if missing else ""
    return " or ".join(str(number) for number in seen) + " per run" + unknown


def steps(runs: list[Run]) -> str:
    rows = []
    for arm, (title, meaning) in ARMS.items():
        own = [run for run in runs if run.arm == arm]
        if arm == "change" and (missed := not_removed(runs)):
            meaning = f"The same as step 2, but our tool tries to take the field out. {missed}"
        name = f"<strong>{title}</strong><br>{meaning}"
        rows.append([name, escape(outcomes(own)), escape(matches(own))])
    return table(["Step", "Result", "Times the field was found"], rows)


def messages(runs: list[Run]) -> str:
    """Show the recorded reason for every step that has one, not only the last step."""
    shown = ""
    for step, arm in enumerate(ARMS, start=1):
        details = dict.fromkeys(run.detail for run in runs if run.arm == arm and run.detail)
        if details:
            shown += f"<p>What was recorded in step {step}:</p>"
            shown += "".join(f"<pre>{escape(text)}</pre>" for text in details)
    return shown


def records(runs: list[Run]) -> str:
    """Name each run's file, so a reader can open the exact record."""
    return ", ".join(code(f"run-{run.arm}-{run.attempt}.json") for run in runs) or "none"


def source(candidate: Candidate, path: str, line: int) -> str:
    url = f"{candidate.repository.rstrip('/')}/blob/{candidate.commit}/{quote(path)}#L{line}"
    return link(url, f"{path}, line {line}")


def test_that_ran(finding: Finding) -> str | None:
    """The exact test, when the audit command recorded it."""
    claims = [item.claim for item in finding.evidence if item.claim.startswith(RAN)]
    return claims[0].removeprefix(RAN) if claims else None


def tested(finding: Finding, candidate: Candidate) -> str:
    """Name the test, and say so when its fake answer sits in another file."""
    test = test_that_ran(finding)
    if test is None:
        return f"Test: {code(candidate.test_id)}"
    fake = next(spot for spot in candidate.locations if spot.role == "mock")
    shown = f"Test that ran: {code(test)}<br>\nFake answer: "
    shown += source(candidate, fake.path, fake.line)
    if fake.path != test.partition("::")[0]:
        shown += ". The test takes it from this shared file. The steps are under Evidence."
    return shown


def skipped(gaps: list[str]) -> str:
    """Fold the files that could not be read, because the list can be long."""
    files = list(dict.fromkeys(gap for gap in gaps if gap.startswith(SKIPPED)))
    if not files:
        return ""
    count = f"{len(files)} file{'s' if len(files) > 1 else ''} could not be read"
    return (
        f"<details><summary>{count}</summary>\n{bullets([escape(gap) for gap in files])}</details>"
    )


def evidence(finding: Finding, candidate: Candidate, rule: Rule) -> str:
    note = (
        f"{link(rule.citation.url, 'GitHub breaking changes')} "
        f"({link(rule.citation.source_url, 'exact text used')}, read {rule.citation.retrieved})"
    )
    rows = [["API version note", note]]
    for role, meaning in PLACES.items():
        if role == "test" and test_that_ran(finding):
            continue
        spots = [spot for spot in candidate.locations if spot.role == role]
        places = "<br>".join(source(candidate, spot.path, spot.line) for spot in spots)
        rows.append([escape(meaning), places or "<em>Not recorded</em>"])
    for item in finding.evidence:
        claim = f'<span class="long">{escape(item.claim)}</span>'
        rows.append([claim, link(item.url, "Source")])
    return table(["What it shows", "Where to check it"], rows)


def version(candidate: Candidate) -> str:
    text = "Which API version the app asks for is not known."
    if candidate.observed_version:
        text = f"The app asks for API version {code(candidate.observed_version)}."
    if candidate.target_version:
        text += f" The replay simulates an upgrade to {code(candidate.target_version)}."
    return text


def names_as_code(text: str) -> str:
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))


def explained(lines: tuple[Line, ...]) -> str:
    """The short explanation: each question once, and after each sentence where to check it."""
    if not lines:
        return ""
    shown = ""
    for question in dict.fromkeys(line.question for line in lines):
        told = []
        for line in lines:
            if line.question == question:
                places = [link(url, text) if url else escape(text) for text, url in line.evidence]
                by = f"Written by AI ({escape(line.model)}). " if line.model else ""
                text = names_as_code(line.text)
                notes = "".join(
                    f"<br><strong>{escape(label)}:</strong> {names_as_code(note)}"
                    for label, note in line.notes
                )
                told.append(f"{text} <small>[{by}{'; '.join(places)}]</small>{notes}")
        shown += f"<dt>{escape(question)}</dt>" + "".join(f"<dd>{item}</dd>" for item in told)
    if any(line.model for line in lines):
        shown += (
            "<dd><small>The AI saw only the app's code. An automatic check looks for made-up names "
            "and numbers in its text, but cannot tell if a sentence is true. It has no say in the "
            "verdict.</small></dd>"
        )
    return f'\n<h3>In short</h3>\n<dl class="long">{shown}</dl>'


def without_private_words(case: CaseResult) -> CaseResult:
    """The same result for a public page, without what a person wrote about it.

    A name, a date or a free note from an approval or a review is taken out here, before any HTML
    exists. So nothing further down can show it, whoever wrote it. That the test was approved, and
    which conclusion a review reached, stays.
    """
    finding = case.finding
    if finding.review:
        nobody = finding.review.model_copy(update={"reviewer": "", "reviewed": None, "basis": ""})
        finding = finding.model_copy(update={"review": nobody})
    return replace(case, finding=finding, approval=APPROVED if case.approval else None)


def section(case: CaseResult, listed: bool = False, public: bool = False) -> str:
    """listed: the files that could not be read are already named at the top of the page."""
    finding, candidate, rule = case.finding, case.candidate, case.rule
    _, meaning = VERDICTS[finding.observation]
    gaps = [gap for gap in candidate.coverage_gaps if not gap.startswith(SKIPPED)]
    limits = [*corrected(finding.limits, case.runs), *gaps, *rule.limits]
    unread = "" if listed else skipped(candidate.coverage_gaps)
    person = review(finding)
    if finding.review and finding.review.reviewer:
        who = f"{finding.review.reviewer}, {finding.review.reviewed}"
        person += f" ({escape(who)}). {escape(finding.review.basis)}"
    warning = f"\n<p><strong>{escape(case.warning)}</strong></p>" if case.warning else ""
    allowed = f"\n<p>{escape(case.approval)}</p>" if case.approval else ""
    # The run files are in our own repository. A visitor of a public page cannot open them.
    kept = " These files are not part of this website." if public else ""
    return f"""<section id="{escape(finding.id)}">
<h2>{escape(candidate.id)}</h2>
<p>Project: {link(candidate.repository, candidate.repository.removeprefix("https://"))}<br>
{tested(finding, candidate)}</p>
<div class="verdict {TONES.get(finding.observation, "unsure")}">
<p>Replay verdict: {verdict(finding)}</p>
<p>{escape(meaning)}</p>{warning}
<p>Human review: {person}</p>
</div>{allowed}{explained(case.explanation)}
<h3>What changed in the API</h3>
<p>{escape(rule.summary)} This starts in version {code(rule.api_version)}. {version(candidate)}</p>
<h3>Why this test was checked</h3>
{bullets([escape(reason) for reason in candidate.reasons])}
<h3>What the replay did</h3>
{steps(case.runs)}
{messages(case.runs)}
<p>Run records behind this verdict: {records(case.runs)}.{kept}</p>
<h3>Evidence</h3>
{evidence(finding, candidate, rule)}
<h3>Limits</h3>
{bullets([escape(limit) for limit in limits])}
{unread}</section>"""


def searched(project: ProjectSummary, found: int, gaps: list[str], public: bool) -> str:
    """Say what was read. Finding nothing is an answer too, but a small one."""
    name = project.repository.removeprefix("https://")
    commit = link(f"{project.repository.rstrip('/')}/tree/{project.commit}", project.commit[:12])
    unread = (
        f" {project.files_skipped} could not be read." if project.files_skipped and not gaps else ""
    )
    changes = [f"{escape(rule.summary)} ({code(rule.api_version)})" for rule in project.rules]
    nothing = (
        ""
        if found
        else f"""
<div class="verdict unsure"><p><strong class="unsure">Nothing to replay</strong></p>
<p>{NOTHING}</p></div>"""
    )
    # A public page names its unread files under each result, so only a page without one needs this.
    partial = (
        f"""
<div class="verdict unsure"><p><strong class="unsure">Incomplete scan</strong></p>
<p>Files that could not be read: {project.files_skipped}. Nothing is known about them, so this report
does not cover the whole project.</p></div>"""
        if project.files_skipped and not (public and found)
        else ""
    )
    return f"""<h2>What was searched</h2>
<p>Project {link(project.repository, name)} at commit {commit}. {project.files_read} Python and
JSON files were read, without running them.{unread} These API changes were checked:</p>
{bullets(changes)}{skipped(gaps)}{partial}{nothing}"""


def without_result(waiting: list[Suspected]) -> str:
    """Candidates that never ran. They stay apart from results, and from each other."""
    groups = [
        (
            "Suspected, not tested",
            (
                "These tests have a fake answer that still holds a removed field. They have not "
                "been replayed, so nothing has been shown about them."
            ),
            [i for i in waiting if i.supported and not is_less_likely(i.candidate)],
        ),
        (
            "Less likely, not tested",
            (
                "These tests also have an old fake answer, but no imports connect the code that "
                "reads the field to the code that asks for the new version. Look at them last. "
                "This order is unproven: a test on new projects had too few bugs to tell if it is "
                "right. So do not skip them."
            ),
            [i for i in waiting if i.supported and is_less_likely(i.candidate)],
        ),
        (
            "Not supported",
            (
                "The tool cannot change this kind of fake answer yet, so it cannot say anything "
                "about these tests."
            ),
            [item for item in waiting if not item.supported],
        ),
    ]
    shown = ""
    for title, meaning, items in groups:
        rows = [
            [
                escape(item.candidate.id),
                code(item.candidate.test_id),
                "<br>".join(
                    source(item.candidate, spot.path, spot.line)
                    for spot in item.candidate.locations
                    if spot.role == "mock"
                ),
                escape(item.reason),
            ]
            for item in items
        ]
        if rows:
            head = ["Candidate", "Test or file", "Old fake answer", "Why there is no result"]
            shown += f"<h2>{title}</h2>\n<p>{meaning}</p>\n{table(head, rows)}\n"
    return shown


def only_counted(waiting: list[Suspected]) -> str:
    """The same tests as numbers only. A public page must not point at code nobody has reviewed."""
    untested = sum(item.supported for item in waiting)
    unsupported = len(waiting) - untested
    counts = []
    if untested:
        counts.append(f"Suspected, not tested: {untested}. No person has approved them to run.")
    if unsupported:
        counts.append(
            f"Not supported: {unsupported}. The tool cannot change this kind of fake answer yet."
        )
    if not counts:
        return ""
    return f"""<h2>Without a result</h2>
<p>Other fake answers in this project may be outdated too. Nothing has been shown about them, so they
are only counted here.</p>
{bullets(counts)}
"""


def results(cases: list[CaseResult]) -> str:
    if not cases:
        return ""
    rows = [
        [
            f'<a href="#{escape(case.finding.id)}">{escape(case.candidate.id)}</a>',
            verdict(case.finding),
            *(
                escape(outcomes([run for run in case.runs if run.arm == arm]))
                for arm in ("original", "control", "change")
            ),
            review(case.finding),
        ]
        for case in cases
    ]
    seen = {case.finding.observation for case in cases}
    words = [
        f"<strong>{title}</strong>: {escape(meaning)}"
        for name, (title, meaning) in VERDICTS.items()
        if name in seen
    ]
    head = ["Case", "Replay verdict", "Original", "Control", "Field removal", "Human review"]
    return f"""{table(head, rows)}
<h2>How to read the verdicts</h2>
{bullets(words)}
<p>The replay verdict is copied from the saved replay results. This page does not decide it.
"Failure shown" is not proof of a bug in the app. Only a person can confirm one, under
"Human review".</p>"""


def document(title: str, body: str, style: str = "", nav: str = "") -> str:
    """A whole page. It has no scripts and may load nothing."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{escape(title)}</title>
<style>
{STYLE}{style}
</style>
</head>
<body>
{nav}<main>
{body}
</main>
</body>
</html>
"""


def render(
    cases: list[CaseResult],
    waiting: list[Suspected] | None = None,
    project: ProjectSummary | None = None,
    title: str = "API Migration Test Auditor report",
    home: str | None = None,
    public: bool = False,
) -> str:
    """home: the address of the page that lists this report, when there is one.

    public: only count the candidates without a result, and name nothing about them. Show no word
    that a person wrote in an approval or a review.
    """
    if public:
        cases = [without_private_words(case) for case in cases]
    waiting = waiting or []
    known = [item.candidate for item in [*cases, *([] if public else waiting)]]
    gaps = [gap for candidate in known for gap in candidate.coverage_gaps]
    # Without any candidate, only the audit itself knows which files it skipped.
    if project and not public:
        gaps += project.skipped
    top = searched(project, len(cases) + len(waiting), gaps, public) if project else ""
    nav = f'<nav><a href="{escape(home)}">All results</a></nav>\n' if home else ""
    replayed = (
        " For each case, the same test was replayed as written, and again while our tool tries to take "
        "the field out of its fake answer."
    )
    commits = {case.candidate.commit for case in cases} | ({project.commit} if project else set())
    saved = (
        "\n<p>This page is about one saved version of the project, commit "
        f"{', '.join(code(commit[:12]) for commit in sorted(commits))}. It does not describe the "
        "project as it is now.</p>"
    )
    body = f"""<h1>{escape(title)}</h1>
<p>Would an app's tests notice that an API stopped sending a field?{replayed if cases else ""}</p>{saved if public else ""}
{top}
{results(cases)}
{only_counted(waiting) if public else without_result(waiting)}
{"".join(section(case, bool(project), public) for case in cases)}"""
    return document(title, body, nav=nav)
