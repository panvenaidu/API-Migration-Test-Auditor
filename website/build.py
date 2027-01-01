"""Build the website: pages about the tool, and one report for each saved audit.

    uv run python website/build.py --out site

It reads records that are already in this repository. It runs no test and needs no network. Each
answer is copied from a saved finding, and never worked out here. The texts are in pages/, the look
is in site.css, and shell.html goes around every page. README.md says how the site goes online.

Only the projects named in PAGES are shown. Nothing looks for more folders on its own, so a new
project appears only when it is added here. Candidates that nobody has tested are only counted,
without a name or a link.
"""

import argparse
import json
import re
import shutil
import sys
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass, replace
from html import escape
from pathlib import Path

from auditor.apifiles.compare import same
from auditor.audit.draft import UNSUPPORTED
from auditor.audit.workspace import Approval, Workspace
from auditor.evidence.explain import QUESTIONS, note_for, sources, the_field
from auditor.evidence.notes import Corpus, saved_notes
from auditor.records import Candidate, Rule
from auditor.reports.load import CaseResult, Line, ProjectSummary, ReportError, Suspected, load
from auditor.reports.page import APPROVED, TONES, VERDICTS, outcomes, render
from auditor.reports.page import NOTHING as NO_TEST

ROOT = Path(__file__).parents[1]
HERE = Path(__file__).parent
ASSETS = ["site.css", "favicon.svg", "fonts", "poster.jpg"]
"""Copied as they are. The demo video is not in this repository: see README.md."""
ADDRESS = "https://api-migration-test-auditor.vercel.app/"
REPOSITORY = ""
"""The address of the public source code, such as "https://github.com/owner/name".

Empty while there is none. Then the website shows no GitHub link and no clone command.
"""
SHELL = (HERE / "shell.html").read_text("utf-8")
RULES = ROOT / "rules/github"
EVALUATION = ROOT / "evaluation"
EXPLAINED = json.loads(Path(__file__).with_name("explained.json").read_text("utf-8"))
"""Which result each saved explanation belongs to. pin.py checked the evidence and wrote it."""
MODEL = json.loads((EVALUATION / "explanations/test-model.json").read_text("utf-8"))["model"]
NOTHING = "nothing_to_replay"
"""The answer of an audit that found no outdated fake answer. It has no finding to copy."""
TOO_WIDE = "GitHub's answers no longer have"
"""Saved explanations say this about every answer. The saved files stay as they are."""
WHERE = {
    "merge_commit_sha": "GitHub removed `merge_commit_sha` from its answers that contain a pull request.",
    "cvss": "`cvss` is missing from GitHub's API description for the newer version, in its "
    "answers about security advisories and Dependabot alerts. There, `cvss_severities` takes "
    "the place of `cvss`.",
}
"""Where GitHub made each change, read from its own note. A new field needs its own sentence here."""
REPLAYED = "This replay is only about the fake answers that the tool found for this one test."
NOTES = {
    "The app reads it in src/plotroom/adapters/store_sqlite/github_sql.py": (
        "This line reads the value from the app's own database, not from GitHub's answer. The app "
        "reads GitHub's answer in `src/plotroom/adapters/github/read.py`. The tool could not read that "
        "file when these results were made."
    ),
    "passes today only because": "“Today” means the saved version of the project that this page is "
    "about, not its newest one.",
    "so they show nothing": "“Nothing” says too much. The runs do show how this test behaved, but "
    "the available evidence is insufficient to reach a reliable verdict.",
}
"""Other saved sentences that need a word of context, and what to say behind them."""
TITLES = {**{name: title for name, (title, _) in VERDICTS.items()}, NOTHING: "Nothing to replay"}


@dataclass(frozen=True)
class Page:
    """One report: a saved audit, or one of the older cases that has only results."""

    title: str
    folder: str
    audit: bool = True


@dataclass(frozen=True)
class Answer:
    """One line on the results page."""

    page: str
    candidate: str | None
    """The candidate it is about, or None when the audit found nothing to replay."""
    expected: str
    text: str
    fix: str | None = None
    """The maintainers' own fix. It shows that the bug was real."""


@dataclass(frozen=True)
class Group:
    title: str
    text: str
    answers: list[Answer]


MERGE = "plotroom-github-2026-03-10-pull-merge-commit-sha"
CROFT = "croft-github-2026-03-10-pull-merge-commit-sha-1"
JAVA = "java-dependency-analyzer-github-2026-03-10-cvss-1"
OGAYN = "ogayn-github-2026-03-10-cvss-1"
PAGES = {
    "plotroom-before": Page("Plotroom, before its fix", "plotroom-broken"),
    "plotroom-after": Page("Plotroom, after its fix", "plotroom-fixed"),
    "croft-before": Page("croft, before its fix", "croft-broken"),
    "croft-after": Page("croft, after its fix", "croft-fixed"),
    "bolens": Page("bolens/.github, before its fix", "bolens-codeql-publish", audit=False),
    "arsi": Page("ARSI, before its fix", "arsi-native-merge", audit=False),
    "java-dependency-analyzer": Page("java-dependency-analyzer", "java-dependency-analyzer"),
    "ogayn": Page("OGAYN", "ogayn"),
}
FAILS, FINE, UNSURE = "replay_failed", "no_regression_observed", "inconclusive"
# What each answer was expected to be is recorded in evaluation/audits/README.md.
GROUPS = [
    Group(
        "Apps with a known bug",
        "In the saved version, each app needed a field that GitHub removed, and its test still "
        "passed. The maintainers fixed these problems themselves, before we ran the tool. So we "
        "knew which answer to expect. Each line says what went wrong in the replayed test.",
        [
            Answer(
                "plotroom-before",
                f"{MERGE}-15",
                FAILS,
                "A finished merge got no review.",
                "https://github.com/mgd43b/plotroom/pull/483",
            ),
            Answer(
                "croft-before",
                CROFT,
                FAILS,
                "A “release now” label was ignored.",
                "https://github.com/vitali87/croft/commit/93f157ab3e1f34cb969ba6cd2976c9e98405069c",
            ),
            Answer(
                "bolens",
                "bolens-codeql-publish",
                FAILS,
                "Security scan results were not published.",
                "https://github.com/bolens/.github/pull/76",
            ),
            Answer(
                "arsi",
                "arsi-native-merge",
                FAILS,
                "A merge was not recognised.",
                "https://github.com/ARSI-LAB/ARSI/pull/79",
            ),
        ],
    ),
    Group(
        "The same apps after the fix",
        "Here the tool should not blame the app. The expected answers were written down before the "
        "runs.",
        [
            Answer(
                "croft-after",
                None,
                NOTHING,
                "The fix took the old field out of the app and the fake answer.",
            ),
            Answer(
                "plotroom-after",
                f"{MERGE}-15",
                UNSURE,
                "The fixed app gets the value from a new place, which this old fake answer does "
                "not know. So this test cannot judge the fix.",
            ),
            Answer(
                "plotroom-after",
                f"{MERGE}-11",
                FINE,
                "A second test. Without the field the app used the fake answer 122 times, not 118. "
                "The tool then refuses to compare the runs.",
            ),
        ],
    ),
    Group(
        "Tests that should pass without the field",
        "Here the tool should stay quiet. The expected answers were written down before the runs. "
        "Each answer is about one test. It does not say that the whole app "
        "can do without the field.",
        [
            Answer(
                "java-dependency-analyzer",
                JAVA,
                FINE,
                "In the code we read, the old field is only the last choice.",
            ),
            Answer(
                "ogayn",
                OGAYN,
                FINE,
                "In the code we read, the app only copies the field into a stored record.",
            ),
            Answer(
                "plotroom-before",
                f"{MERGE}-11",
                FINE,
                "The second test again, before the fix. In this test the app gets the value elsewhere.",
            ),
        ],
    ),
]
EXAMPLE = ("croft-before", CROFT)


# Step 1. Join the saved records of one page.


def saved(file: str, name: str, identity: dict) -> dict:
    """One saved explanation. Its evidence must be the evidence recorded for this result."""
    case = json.loads((EVALUATION / f"explanations/{file}.json").read_text("utf-8"))["cases"][name]
    if case["evidence_sha256"] != identity["evidence_sha256"]:
        raise ReportError(f"{file}: {name} explains other evidence than explained.json says")
    return case


def correction(rule: Rule, corpus: Corpus) -> str:
    """What is right about a field: where GitHub removed it, and how much of that our rule supports.

    The two numbers come from GitHub's note and from the rule, so they cannot grow old here. They say
    nothing about a replay: that only ever touches the fake answers of its one test. For a fake
    written as a dictionary that is one answer. A fake made with HTTPX may give several.
    """
    field = the_field(rule)
    if field not in WHERE:
        raise ReportError(f"{rule.id}: nobody has written where GitHub removed {field}")
    listed = {same(place) for place in note_for(rule, corpus).endpoints}
    ours = {same(f"{match.method} {match.route}") for match in rule.matches} & listed
    supports = "all" if ours == listed else len(ours)
    return (
        f"This sentence says too much. {WHERE[field]} GitHub's note lists {len(listed)} affected "
        f"endpoints. "
        f"Our rule supports {supports} of them. {REPLAYED} "
        "We added this note later and left the saved sentence as it was."
    )


def notes(text: str, right: str) -> tuple[tuple[str, str], ...]:
    """What a visitor should know about one saved sentence, with a label for each note."""
    found = [("Correction", right)] if TOO_WIDE in text else []
    return (*found, *(("Note", note) for words, note in NOTES.items() if words in text))


def explain(case: CaseResult) -> CaseResult:
    """Add the explanation saved for exactly this finding, at this commit of this project.

    The model's sentences exist only for the 5 test cases. The owner checked all 10 of them.
    """
    finding, candidate = case.finding, case.candidate
    this = (finding.id, candidate.repository, candidate.commit)
    names = [
        name
        for name, item in EXPLAINED.items()
        if (item["finding_id"], item["repository"], item["commit"]) == this
    ]
    if len(names) != 1:
        raise ReportError(f"{finding.id}: {len(names)} saved explanations, expected one")
    (name,) = names
    which = "practice" if name.startswith("plotroom") else "test"
    parts = [(saved(f"{which}-template", name, EXPLAINED[name]), "sentences", None)]
    if which == "test":
        parts.append((saved("test-model", name, EXPLAINED[name]), "added", MODEL))
    corpus = saved_notes()
    shown, right = sources(case, corpus), correction(case.rule, corpus)
    lines = []
    for part, key, model in parts:
        if part["verdict"] != finding.observation:
            raise ReportError(f"{finding.id}: explained as {part['verdict']}")
        for line in part[key]:
            places = tuple(shown[cited] for cited in line["cites"])
            text = line["text"]
            lines.append(Line(QUESTIONS[line["part"]], text, places, model, notes(text, right)))
    return replace(case, explanation=tuple(lines))


def read_page(page: Page) -> tuple[list[CaseResult], list[Suspected], ProjectSummary | None]:
    """What one report shows. An audit without results is an audit that found nothing to replay."""
    if not page.audit:
        cases = load(EVALUATION / "results/replay" / page.folder, ROOT / "examples", RULES)
        return [explain(case) for case in cases], [], None

    work = Workspace(EVALUATION / "audits" / page.folder, RULES)
    record = work.audit()
    candidates = work.candidates()
    results = EVALUATION / "results/audit" / page.folder
    cases = load(results, work.folder / "candidates", RULES) if candidates else []
    finished = []
    for case in cases:
        name = case.candidate.id
        # The record must be there and valid. Its names, dates and notes are not even passed on.
        Approval.model_validate_json(work.approval_file(name).read_bytes())
        finished.append(replace(explain(case), approval=APPROVED))
    done = {case.candidate.id for case in cases}
    waiting = []
    for candidate in candidates:
        if candidate.id not in done:
            supported = work.draft(candidate.id).adapter is not None
            reason = "No person has approved it to run." if supported else UNSUPPORTED
            waiting.append(Suspected(candidate, work.rules[candidate.rule_id], reason, supported))
    project = ProjectSummary(
        record.repository,
        record.commit,
        record.files_read,
        record.files_skipped,
        list(work.rules.values()),
    )
    return finished, waiting, project


# Step 2. What the texts copy from the saved records.


def actual(answer: Answer, cases: list[CaseResult]) -> tuple[str, str]:
    """The saved answer and where to read about it. Never the expected one."""
    link = f"{answer.page}.html"
    if answer.candidate is None:
        if cases:
            raise ReportError(f"{answer.page}: has results, so it is not 'nothing to replay'")
        return NOTHING, link
    for case in cases:
        if case.candidate.id == answer.candidate:
            return case.finding.observation, f"{link}#{case.finding.id}"
    raise ReportError(f"{answer.page}: no result for {answer.candidate}")


def shown(answer: Answer, cases: list[CaseResult]) -> str:
    observed, link = actual(answer, cases)
    right = observed == answer.expected
    expected = "As expected" if right else f"Expected: {TITLES[answer.expected]}"
    fix = f' <a href="{escape(answer.fix)}">Their fix</a>' if answer.fix else ""
    return f"""<li>
<div><a href="{escape(link)}">{escape(PAGES[answer.page].title)}</a>
<p>{escape(answer.text)}{fix}</p></div>
<div><strong class="{TONES.get(observed, "unsure")}">{TITLES[observed]}</strong>
<p><small>{expected}</small></p></div>
</li>"""


def replayed(cases: list[CaseResult]) -> dict[str, str]:
    """What each step of one real replay ended with, from its saved runs."""
    (case,) = [case for case in cases if case.candidate.id == EXAMPLE[1]]
    ended = {}
    for arm in ("original", "control", "change"):
        # "Failed 3 of 3" has one word for the outcome. Runs that disagree would need another page.
        word, count = outcomes([run for run in case.runs if run.arm == arm]).split(" ", 1)
        ended[arm] = f"<strong>{escape(word)}</strong> <span>{escape(count)} runs</span>"
    return ended


def known_bug(answer: Answer, cases: list[CaseResult]) -> str:
    """One line on the first page about a bug that its maintainers fixed."""
    observed, link = actual(answer, cases)
    name = PAGES[answer.page].title.partition(",")[0]
    return f"""<li><h3>{escape(name)}</h3>
<p>{escape(answer.text)} <strong class="{TONES.get(observed, "unsure")}">{TITLES[observed]}</strong></p>
<p><a href="{escape(link)}">Report</a> &nbsp; <a href="{escape(answer.fix)}">Their fix</a></p></li>"""


WORDS = {
    **dict(VERDICTS.values()),
    TITLES[NOTHING]: NO_TEST,
    "Suspected, not tested": (
        "A test whose fake answer still has a removed field. It has not been replayed, so nothing has "
        "been shown about it."
    ),
    "Human review": (
        "A person read the app's code and wrote down if it is a real bug. No report here has one yet. "
        "For the four known bugs, the maintainers fixed the problem themselves, and we link their "
        "fixes. A failed replay alone does not confirm a bug."
    ),
}
"""What each word means. The reports use the same sentences for the same verdicts."""
EXAMPLES = {
    TITLES[UNSURE]: (
        "For example, the field was never found while the test ran, so nothing was taken out. Or the "
        "app asked for something that the old fake answer does not know."
    ),
    TITLES["unsupported"]: "For example, it cannot change this kind of fake answer yet.",
}


def meanings() -> str:
    return "\n".join(
        f"<dt>{escape(word)}</dt><dd>{escape(' '.join([meaning, EXAMPLES.get(word, '')]).strip())}</dd>"
        for word, meaning in WORDS.items()
    )


def filled(results: dict[str, list[CaseResult]]) -> dict[str, str]:
    """Everything in the texts that comes from saved records, by the name of its {{place}}."""
    answers = [answer for group in GROUPS for answer in group.answers]
    groups = "".join(
        f"<h3>{escape(group.title)}</h3>\n<p>{escape(group.text)}</p>\n"
        f'<ul class="answers">\n'
        + "\n".join(shown(answer, results[answer.page]) for answer in group.answers)
        + "\n</ul>\n"
        for group in GROUPS
    )
    return {
        **replayed(results[EXAMPLE[0]]),
        "bugs": "\n".join(known_bug(a, results[a.page]) for a in GROUPS[0].answers),
        "right": str(sum(actual(a, results[a.page])[0] == a.expected for a in answers)),
        "total": str(len(answers)),
        "projects": str(len({page.title.partition(",")[0] for page in PAGES.values()})),
        "groups": groups,
        "meanings": meanings(),
        **case_study("croft", results["croft-before"], CROFT),
        **case_study("plotroom", results["plotroom-before"], f"{MERGE}-15"),
    }


def pinned(candidate: Candidate, role: str) -> str:
    """The address of one line of a project, at the commit that was read."""
    (place,) = [spot for spot in candidate.locations if spot.role == role]
    return escape(f"{candidate.repository}/blob/{candidate.commit}/{place.path}#L{place.line}")


def case_study(name: str, cases: list[CaseResult], candidate: str) -> dict[str, str]:
    """What the examples page copies from one saved result."""
    (case,) = [case for case in cases if case.candidate.id == candidate]
    seen = {}
    for arm in ("original", "control", "change"):
        runs = [run for run in case.runs if run.arm == arm]
        seen[f"{name}_{arm}"] = escape(outcomes(runs))
    failures = {run.detail for run in case.runs if run.arm == "change"}
    (failure,) = failures
    return {
        **seen,
        f"{name}_failure": escape(failure.strip()),
        f"{name}_verdict": TITLES[case.finding.observation],
        f"{name}_tone": TONES.get(case.finding.observation, "unsure"),
        f"{name}_report": f"{name}-before.html#{case.finding.id}",
        f"{name}_commit": escape(case.candidate.commit[:12]),
        f"{name}_mock": pinned(case.candidate, "mock"),
        f"{name}_version": pinned(case.candidate, "version_header"),
        f"{name}_read": pinned(case.candidate, "field_read"),
        f"{name}_test": escape(case.finding.evidence[0].url),
    }


def public_code(repository: str) -> dict[str, str]:
    """The links and commands that only work once the source code is public."""
    if not repository:
        return {
            "code_nav": "",
            "code_button": "",
            "code_footer": "",
            "install": (
                "<p>The source code is not public yet. The commands below show how the tool is "
                "used once you have it.</p>"
            ),
        }
    address = escape(repository)
    folder = escape(repository.rstrip("/").rpartition("/")[2])
    return {
        "code_nav": f'<a href="{address}">GitHub</a>',
        "code_button": f'<a class="button quiet" href="{address}">View on GitHub</a>',
        "code_footer": f'<a href="{address}">Source code on GitHub</a>',
        "install": f"""<p>Install the command with <a href="https://docs.astral.sh/uv/">uv</a>:</p>
<pre><code>uv tool install git+{address}
auditor --version</code></pre>
<p>Or work in a copy of the source. There, write <code>uv run auditor</code> instead of \
<code>auditor</code>.</p>
<pre><code>git clone {address}
cd {folder}
uv sync --locked
uv run auditor check rules examples</code></pre>""",
    }


# Step 3. The same frame around every page.


def fill(text: str, values: dict[str, str]) -> str:
    """Put the values into their places. A place without a value stops the build."""
    return re.sub(r"{{(\w+)}}", lambda place: values[place[1]], text)


def framed(
    name: str, kind: str, title: str, description: str, body: str, code: dict[str, str]
) -> str:
    page = fill(
        SHELL,
        {
            "address": escape(ADDRESS + ("" if name == "index.html" else name)),
            "code_nav": code["code_nav"],
            "code_footer": code["code_footer"],
            "kind": kind,
            "title": escape(title),
            "description": escape(description),
            "body": body.strip(),
        },
    )
    here = f'<a href="{name}">'
    top, main, rest = page.partition("<main")
    page = top.replace(here, f'{here[:-1]} aria-current="page">') + main + rest
    if name == "404.html":
        # The host shows this page at whatever address was asked for, also inside a folder.
        page = re.sub(r' (href|src)="(?![a-z]+:|[/#])', r' \1="/', page)
        page = re.sub(r'\n<link rel="canonical"[^>]*>\n<meta property="og:url"[^>]*>', "", page)
    return page


def named_cells(table: re.Match) -> str:
    """Give each cell the name of its column. A phone shows it, because it has no room for the top."""
    heads = re.findall(r'<th scope="col">(.*?)</th>', table[0])
    if not heads:
        return table[0]
    rows = []
    for row in table[0].split("<tr>"):
        cells = iter(heads[len(heads) - row.count("<td>") :])
        rows.append(re.sub("<td>", lambda _: f'<td data-name="{next(cells)}">', row))  # noqa: B023
    return "<tr>".join(rows)


def whole_options(code: re.Match) -> str:
    """Keep an option such as --reviewer on one line, so that nobody copies half of it."""
    return re.sub(r"(?<![\w-])(--[a-z][a-z-]*)", r'<span class="opt">\1</span>', code[0])


def text_page(file: Path, values: dict[str, str]) -> str:
    """One of our own pages. Its first two lines hold the title and the description."""
    text = file.read_text("utf-8")
    title, description = re.findall(r"^<!-- \w+: (.*) -->$", text, re.MULTILINE)
    body = fill(re.sub(r"^<!-- .* -->\n", "", text, flags=re.MULTILINE), values)
    body = re.sub(r"<table>.*?</table>", named_cells, body, flags=re.DOTALL)
    body = re.sub(r"<code>.*?</code>", whole_options, body, flags=re.DOTALL)
    kind = "home" if file.stem == "index" else "page"
    return framed(file.name, kind, title, description, body, values)


def report_page(name: str, title: str, report: str, code: dict[str, str]) -> str:
    """A report in the website's frame. Only its look changes, never a word of it."""
    body = report.partition("<main>")[2].rpartition("</main>")[0]
    back = '<p><a href="results.html">All results</a></p>\n'
    about = (
        f"The saved audit report about {title}: what changed in the API and what the replay showed."
    )
    return framed(
        name, "report", f"{title} · API Migration Test Auditor", about, back + body.strip(), code
    )


def build(repository: str | None = None) -> Iterator[tuple[str, str]]:
    """Every page of the website, as (name, text)."""
    code = public_code(REPOSITORY if repository is None else repository)
    results = {}
    for name, page in PAGES.items():
        cases, waiting, project = read_page(page)
        results[name] = cases
        report = render(cases, waiting, project, page.title, public=True)
        yield f"{name}.html", report_page(f"{name}.html", page.title, report, code)
    values = filled(results) | code
    for file in sorted((HERE / "pages").glob("*.html")):
        yield file.name, text_page(file, values)


def indexes(pages: list[str]) -> dict[str, str]:
    """Tell search engines which pages there are."""
    listed = "".join(
        f"<url><loc>{escape(ADDRESS + ('' if name == 'index.html' else name))}</loc></url>\n"
        for name in sorted(pages)
        if name != "404.html"
    )
    return {
        "robots.txt": f"User-agent: *\nAllow: /\nSitemap: {ADDRESS}sitemap.xml\n",
        "sitemap.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{listed}</urlset>\n'
        ),
    }


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Build the website from saved results.")
    parser.add_argument("--out", type=Path, default=Path("site"), help="folder (default site)")
    parser.add_argument(
        "--public-code",
        action="store_true",
        help="include source and install links from pyproject.toml",
    )
    args = parser.parse_args(argv)
    out = args.out
    try:
        repository = None
        if args.public_code:
            project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
            repository = project["urls"]["Repository"]
        files = dict(build(repository))
        # An old page left in the folder could show something that was taken out since.
        expected = set(files) | {"sitemap.xml", "robots.txt", "demo.mp4", "demo.vtt"} | set(ASSETS)
        expected.update(f"fonts/{p.name}" for p in (HERE / "fonts").iterdir() if p.is_file())
        if out.is_symlink():
            raise ReportError(f"{out}: use a directory, not a symbolic link")
        if old := sorted(
            p.relative_to(out).as_posix()
            for p in out.rglob("*")
            if p.is_symlink() or p.relative_to(out).as_posix() not in expected
        ):
            raise ReportError(
                f"{out}: holds unexpected files ({', '.join(old)}). Use an empty folder"
            )
    except (OSError, ValueError) as error:
        print(error, file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    for name, text in {**files, **indexes(list(files))}.items():
        (out / name).write_text(text, encoding="utf-8")
    for name in ASSETS:
        if (HERE / name).is_dir():
            shutil.copytree(HERE / name, out / name, dirs_exist_ok=True)
        else:
            shutil.copy(HERE / name, out / name)
    print(f"{len(files)} pages. Open {out / 'index.html'} in a browser")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
