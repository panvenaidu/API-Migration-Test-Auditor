"""Check the website that website/build.py makes from the saved results. No network is used."""

import importlib.util
import json
import re
import shutil
import sys
from dataclasses import replace
from datetime import date
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest

from auditor.audit.run import allowed
from auditor.audit.workspace import Approval
from auditor.records import Review
from auditor.reports.load import ReportError
from auditor.reports.page import render

SCRIPT = Path(__file__).parents[1] / "website/build.py"
SHOWN = {
    "github.com/mgd43b/plotroom",
    "github.com/vitali87/croft",
    "github.com/bolens/.github",
    "github.com/ARSI-LAB/ARSI",
    "github.com/rcw3bb/java-dependency-analyzer",
    "github.com/Or-Harari/OGAYN",
    # GitHub's own change notes.
    "github.com/github/docs",
}


def load_script(file):
    spec = importlib.util.spec_from_file_location(file.stem, file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[file.stem] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def site():
    yield load_script(SCRIPT)
    del sys.modules[SCRIPT.stem]


@pytest.fixture(scope="module")
def pages(site):
    return dict(site.build())


@pytest.fixture
def results(site):
    return {name: site.read_page(page)[0] for name, page in site.PAGES.items()}


OURS = {"index", "how-it-works", "examples", "results", "get-started", "404"}
"""The pages with our own texts. The others are reports."""


def test_every_link_inside_the_website_works(site, pages):
    assert pages.keys() == {f"{name}.html" for name in OURS | site.PAGES.keys()}
    files = {*pages, *(str(f.relative_to(site.HERE)) for f in site.HERE.rglob("*") if f.is_file())}
    for name, text in pages.items():
        for link in re.findall(r'href="([^"]+)"', text):
            if not link.startswith("https://"):
                file, _, place = link.removeprefix("/").partition("#")
                assert f'id="{place}"' in pages[file or name] if place else file in files


def test_nothing_comes_from_other_sites_and_nothing_runs(site, pages):
    for name, text in pages.items():
        policy = re.search(r'Content-Security-Policy" content="([^"]+)"', text)[1]
        assert policy.startswith("default-src 'none'; ")
        assert set(re.findall(r"-src (\S+?);?(?= |$)", policy)) == {"'none'", "'self'"}
        assert not re.search(
            r"<script|<img|<form|<iframe|<style| style=|url\(|@import| on\w+=", text
        )
        loaded = re.findall(r'(?:src|poster)="([^"]+)"', text)
        assert loaded == (["poster.jpg", "demo.mp4", "demo.vtt"] if name == "index.html" else [])
        root = "/" if name == "404.html" else ""
        canonical = site.ADDRESS + ("" if name == "index.html" else name)
        assert re.findall(r'<link [^>]*href="([^"]+)"', text) == [
            *([] if root else [canonical]),
            f"{root}favicon.svg",
            f"{root}fonts/archivo.woff2",
            f"{root}site.css",
        ]
    look = (site.HERE / "site.css").read_text()
    assert set(re.findall(r"url\(([^)]+)\)", look)) == {
        "fonts/archivo.woff2",
        "fonts/martian-mono.woff2",
    }
    assert "@import" not in look


def test_every_page_has_the_frame_and_its_own_title(pages):
    titles = [re.search("<title>(.*)</title>", text)[1] for text in pages.values()]
    assert len(set(titles)) == len(pages)
    for name, text in pages.items():
        assert "{{" not in text
        assert text.count("<h1>") == 1
        here = 'aria-current="page"'
        shown = name.removesuffix(".html") in OURS - {"index", "404"}
        assert text.count(here) == shown, name


def test_a_report_in_the_frame_keeps_every_word(site, pages):
    for name, page in site.PAGES.items():
        report = render(*site.read_page(page), page.title, public=True)
        body = report.partition("<main>")[2].rpartition("</main>")[0].strip()
        assert body in pages[f"{name}.html"]


def test_the_first_page_shows_the_saved_runs_and_not_a_fixed_text(site, results):
    (case,) = results["croft-before"]
    assert site.replayed([case]) == {
        "original": "<strong>Passed</strong> <span>3 of 3 runs</span>",
        "control": "<strong>Passed</strong> <span>3 of 3 runs</span>",
        "change": "<strong>Failed</strong> <span>3 of 3 runs</span>",
    }
    runs = [run.model_copy(update={"outcome": "passed"}) for run in case.runs]
    assert "Passed" in site.replayed([replace(case, runs=runs)])["change"]


def test_a_place_without_a_value_stops_the_build(site):
    with pytest.raises(KeyError):
        site.fill("{{nothing}}", {})


def test_the_numbers_in_our_texts_are_those_of_the_results_page_in_docs(pages):
    known = " ".join((SCRIPT.parents[1] / "docs/results.md").read_text().replace("*", "").split())
    text = " ".join(" ".join(pages[f"{name}.html"] for name in OURS).split())
    for number in (
        *("6 of 9", "8 of 13", "24 of 26", "21 of 26", "15 of 20", "19 of 20", "10 of 10"),
        *("8 of 27", "25.8", "15.8", "17.5", "122 times", "68 removed"),
    ):
        assert number in known, number
        assert number in text, number


def test_only_the_listed_projects_are_named(pages):
    # Only projects chosen on purpose may be named, so a new name needs a change here.
    text = "".join(pages.values()).replace("raw.githubusercontent.com", "github.com")
    assert set(re.findall(r"//(github\.com/[\w.-]+/[\w.-]+)", text)) == SHOWN


def test_the_results_page_counts_the_wrong_answer_too(pages):
    page = pages["results.html"]
    assert "9 of 10 replay outcomes matched" in page
    assert page.count("As expected") == 9
    assert page.count("Expected: No problem seen") == 1


def test_an_answer_comes_from_the_finding_and_not_from_what_we_expected(site, results):
    (case,) = results["croft-before"]
    finding = case.finding.model_copy(update={"observation": "inconclusive"})
    results["croft-before"] = [replace(case, finding=finding)]
    values = site.filled(results)
    assert (values["right"], values["total"]) == ("8", "10")
    assert "Expected: Failure shown" in values["groups"]
    assert "Inconclusive" in values["bugs"]


def test_a_missing_result_stops_the_build(site, results):
    results["croft-before"] = []
    with pytest.raises(ValueError):
        site.filled(results)
    with pytest.raises(ReportError, match="no result for"):
        site.actual(site.GROUPS[0].answers[1], [])


def test_nothing_to_replay_is_refused_when_there_are_results(site, results):
    answer = next(a for group in site.GROUPS for a in group.answers if a.candidate is None)
    assert site.actual(answer, results["croft-after"])[0] == site.NOTHING
    with pytest.raises(ReportError, match="has results"):
        site.actual(answer, results["croft-before"])


def test_an_explanation_belongs_to_one_exact_result(site, results):
    (croft,) = results["croft-before"]
    for part, change in [
        ("finding", {"id": "another-finding"}),
        ("candidate", {"commit": "0" * 40}),
        ("candidate", {"repository": "https://github.com/someone/else"}),
    ]:
        other = replace(croft, **{part: getattr(croft, part).model_copy(update=change)})
        with pytest.raises(ReportError, match="0 saved explanations"):
            site.explain(other)
    changed = croft.finding.model_copy(update={"observation": "inconclusive"})
    with pytest.raises(ReportError, match="explained as replay_failed"):
        site.explain(replace(croft, finding=changed))


def test_swapped_explanations_with_the_same_verdict_are_refused(site, results, monkeypatch):
    # Both say "failure shown", so the verdict alone would not notice.
    pinned = site.EXPLAINED
    swapped = {**pinned, "arsi": pinned["bolens"], "bolens": pinned["arsi"]}
    monkeypatch.setattr(site, "EXPLAINED", swapped)
    for name in ("arsi", "bolens"):
        with pytest.raises(ReportError, match="explains other evidence"):
            site.explain(results[name][0])


@pytest.mark.parametrize("file", ["test-template", "test-model"])
def test_the_fixed_and_the_ai_text_must_use_the_same_evidence(site, file):
    with pytest.raises(ReportError, match=f"{file}: arsi explains other evidence"):
        site.saved(file, "arsi", {"evidence_sha256": "0" * 64})


def test_the_identities_are_those_of_the_explained_cases(site):
    run = load_script(SCRIPT.parents[1] / "evaluation/explanations/run.py")
    explained = {}
    for which, names in run.SETS.items():
        saved = json.loads((run.FOLDER / f"{which}-template.json").read_text())["cases"]
        cases = run.cases(which)
        for name in names:
            explained[name] = {
                "finding_id": cases[name].finding.id,
                "repository": cases[name].candidate.repository,
                "commit": cases[name].candidate.commit,
                "evidence_sha256": saved[name]["evidence_sha256"],
            }
    assert site.EXPLAINED == explained


def test_untested_candidates_are_only_counted(site, pages):
    hidden = 0
    for name, page in site.PAGES.items():
        text = pages[f"{name}.html"]
        cases, waiting, _ = site.read_page(page)
        tested = {(s.path, s.line) for case in cases for s in case.candidate.locations}
        known = "".join(case.candidate.test_id + " " + str(case.finding.evidence) for case in cases)
        for item in waiting:
            hidden += 1
            assert not re.search(rf"{re.escape(item.candidate.id)}(?!\d)", text)
            if item.candidate.test_id not in known:
                assert item.candidate.test_id not in text
            for spot in item.candidate.locations:
                if spot.role in ("mock", "test") and (spot.path, spot.line) not in tested:
                    assert f'{spot.path}#L{spot.line}"' not in text
    assert hidden == 32
    assert "Suspected, not tested: 6." in pages["java-dependency-analyzer.html"]


def test_ai_sentences_are_marked(pages):
    assert pages["croft-before.html"].count("Written by AI (qwen3.5:9b)") == 2
    assert "Written by AI" not in pages["plotroom-before.html"]


def told(text):
    """Each answer of the short explanations, as a visitor reads it."""
    items = re.findall(r"<dd>(.*?)</dd>", text, re.DOTALL)
    return [unescape(re.sub(r"<[^>]+>", "", item)) for item in items]


def test_a_saved_sentence_that_says_too_much_has_a_correction_next_to_it(pages):
    corrected = {"merge_commit_sha": 0, "cvss": 0}
    for name, text in pages.items():
        for item in told(text):
            if "answers no longer have" not in item:
                assert "Correction:" not in item, name
                continue
            sentence, _, correction = item.partition("Correction:")
            (field,) = [field for field in corrected if f"no longer have {field}." in sentence]
            corrected[field] += 1
            # What GitHub changed, and apart from that, how much of it our rule covers.
            if field == "merge_commit_sha":
                assert (
                    "GitHub removed merge_commit_sha from its answers that contain a pull" in item
                )
                assert "GitHub's note lists 20 affected endpoints." in correction
                assert "Our rule supports 2 of them." in correction
            else:
                assert "answers about security advisories and Dependabot alerts" in correction
                assert "cvss_severities takes the place of cvss" in correction
                assert "GitHub's note lists 13 affected endpoints." in correction
                assert "Our rule supports all of them." in correction
            # What was replayed is another matter, and gets its own sentence.
            assert (
                "This replay is only about the fake answers that the tool found for" in correction
            )
            assert "left the saved sentence as it was" in correction
    assert corrected == {"merge_commit_sha": 7, "cvss": 2}


def test_a_correction_counts_and_never_guesses(site, results):
    corpus = site.saved_notes()
    (arsi,) = results["arsi"]
    # A rule for one place more says so by itself.
    third = arsi.rule.matches[0].model_copy(update={"method": "PATCH"})
    wider = arsi.rule.model_copy(update={"matches": [*arsi.rule.matches, third]})
    assert "supports 3 of them" in site.correction(wider, corpus)
    # A place that GitHub does not list never counts as covered.
    strange = arsi.rule.matches[0].model_copy(update={"route": "/made/up"})
    other = arsi.rule.model_copy(update={"matches": [*arsi.rule.matches, strange]})
    assert "supports 2 of them" in site.correction(other, corpus)
    # Another field needs its own sentence, written by someone who read GitHub's note.
    match = arsi.rule.matches[0].model_copy(update={"field_path": "assignee"})
    unknown = arsi.rule.model_copy(update={"matches": [match]})
    with pytest.raises(ReportError, match="where GitHub removed assignee"):
        site.correction(unknown, corpus)


def counts_a_replay(text):
    """Sentences that give a replay a number of endpoints. It has none: it runs one test."""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(text.split()))
    count = r"\b(\d+|all|every|both|one|two)\b (of (them|these|the)\b|(\w+ )?endpoints?\b)"
    return [s for s in sentences if re.search(r"\breplay", s) and re.search(count, s)]


def test_what_a_rule_supports_is_never_called_what_a_replay_tested(site, pages, results):
    for text in pages.values():
        for item in told(text):
            assert counts_a_replay(item) == []
    corpus = site.saved_notes()
    # Fakes written as a dictionary (croft) and fakes made with HTTPX (Plotroom, ogayn).
    for page in ("croft-before", "plotroom-before", "ogayn"):
        assert counts_a_replay(site.correction(results[page][0].rule, corpus)) == []
    # The check finds what the reviewer found, and some other ways to say it.
    for wrong in (
        "It lists 20. Our rule, and so this replay, covers only 2 of them.",
        "This replay covers all of them.",
        "The replay tested 2 affected endpoints.",
    ):
        assert len(counts_a_replay(wrong)) == 1, wrong


def test_the_results_page_does_not_give_each_project_one_version(site, pages):
    # croft and Plotroom are shown before and after their fix.
    seen = {}
    for name, page in site.PAGES.items():
        commit = re.search(r"commit <code>(\w+)</code>|commit (\w{12})", pages[f"{name}.html"])
        seen.setdefault(page.title.partition(",")[0], set()).add(commit.group())
    assert sorted(len(commits) for commits in seen.values()) == [1, 1, 1, 1, 2, 2]
    text = " ".join(pages["results.html"].split())
    assert "at one saved version" not in text
    assert "Each report describes a specific saved version of a project." in text
    assert "The project may have changed since." in text


def test_the_notes_leave_the_saved_sentences_as_they_were(site, results):
    folder = SCRIPT.parents[1] / "evaluation/explanations"
    for name in ("arsi", "bolens", "croft-before", "java-dependency-analyzer", "ogayn"):
        (case,) = results[name]
        saved = "croft-broken" if name == "croft-before" else name
        for file, key, ai in [("template", "sentences", False), ("model", "added", True)]:
            texts = json.loads((folder / f"test-{file}.json").read_text())["cases"][saved][key]
            shown = [line.text for line in case.explanation if bool(line.model) == ai]
            assert shown == [line["text"] for line in texts]
        assert sum(label == "Correction" for line in case.explanation for label, _ in line.notes)


def test_other_saved_sentences_get_a_word_of_context(pages):
    items = [item for text in pages.values() for item in told(text)]
    today = [item for item in items if "passes today only because" in item]
    nothing = [item for item in items if "so they show nothing" in item]
    database = [item for item in items if "The app reads it in src/plotroom/" in item]
    assert len(database) == 4
    assert all("Note: This line reads the value from the app's own database" in i for i in database)
    assert len(today) == 4
    assert all("Note: “Today” means the saved version of the project" in item for item in today)
    assert len(nothing) == 2
    assert all("Note: “Nothing” says too much." in item for item in nothing)


def test_the_pages_do_not_say_more_than_the_runs_show(site, pages):
    text = " ".join(" ".join(pages.values()).split())
    for claim in (
        "matches the new API",
        "Every report links",
        "We learned nothing",
        "nothing can be concluded",
        "no tracking",
        "Today the test passes",
        "do not need the field",
        "Nothing else reads it",
        "own fix is the proof",
        "true only for the GitHub answers",
        "may still have a bug",
    ):
        assert claim not in text, claim
    first = " ".join(pages["results.html"].split())
    assert "Reports link to the available API documentation" in first
    assert "If nothing was replayed, there is no replay evidence to show." in first
    assert "Each answer is about one test. It does not say that the whole app" in first


def test_the_reports_and_the_results_page_explain_a_word_the_same_way(site, pages):
    (glossary,) = re.findall(r'<dl class="words">.*?</dl>', pages["results.html"], re.DOTALL)
    first = told(glossary)
    words = re.findall(r"<dt>(.*?)</dt>", glossary)
    assert words == [
        "Failure shown",
        "No problem seen",
        "Inconclusive",
        "Not supported",
        "Nothing to replay",
        "Suspected, not tested",
        "Human review",
    ]
    reports = unescape(" ".join(text for name, text in pages.items() if name[:-5] not in OURS))
    for word, meaning in list(zip(words, first, strict=True))[:5]:
        # No saved result is "not supported", so no report has to explain it.
        used = meaning.partition(" For example")[0] in reports
        assert used == (word != "Not supported"), word
    assert "insufficient to reach a reliable verdict" in first[words.index("Inconclusive")]


def test_a_report_without_a_replay_does_not_speak_of_one(pages):
    page = pages["croft-after.html"]
    assert "Nothing to replay" in page
    assert "was replayed" not in page
    assert "Execution approved" not in page
    assert "Run records" not in page


def test_a_report_says_which_saved_version_it_is_about(site, pages, results):
    for name, cases in results.items():
        assert "It does not describe the project as it is now." in " ".join(
            pages[f"{name}.html"].split()
        )
        for case in cases:
            assert f"commit <code>{case.candidate.commit[:12]}</code>" in pages[f"{name}.html"]


PRIVATE = {
    "a macOS folder": r"/Users/\w",
    "a Linux folder": r"/(home|root|mnt|tmp)/\w",
    "a Windows folder": r"[A-Za-z]:\\\w",
    "a mail address": r"[\w.+-]+@[\w-]+\.\w+",
    "an access token": r"gh[pousr]_\w{8}|github_pat_|xox[abprs]-|eyJ\w{8}|[Bb]earer \w{8}",
    "an API key": r"\bsk-[\w-]{8}|\bAKIA\w{8}|\bAIza\w{8}",
    "a login": r"PRIVATE KEY|//[^/\s\"]+:[^/\s\"]+@|(?i:password|passwd|secret|api[_-]?key)\s*[=:]\s*\w",
    "a conversation": r"\b(cmsg|chan|session|cse|conv)_\w{6}|claude\.ai/|chatgpt\.com/",
    "an internal note": r"(?i)project chat|decision card|filled in the draft|ran this command|Claude (code )?(filled|changed|ran|prepared)",
    "who allowed it": r"(?i)allowed to run by|approved (by|on) |reviewed by|(?<!--)(?<!AI )reviewer",
    "private evaluation material": r"(?i)auditor-(private|test|final|timing)|evaluation-private|project-files|private-\d|labels[\w-]*\.json|held-out",
}
"""What must never be in a page, in the text or anywhere in its HTML."""


def private_in(text):
    """Look at the whole file, so also at comments, links and attributes, written out or escaped."""
    return {
        name
        for name, pattern in PRIVATE.items()
        if re.search(pattern, text) or re.search(pattern, unescape(text))
    }


# All made up. None of these is, or was, a real name, address or key.
MADE_UP = {
    "a macOS folder": "/Users/quillfeather/Secret-Folder",
    "a Linux folder": "/home/quillfeather/notes",
    "a Windows folder": "C:\\Users\\quillfeather",
    "a mail address": "quillfeather@example.org",
    "an access token": "ghp_0000MADEUP0000",
    "an API key": "sk-made-up-00000000",
    "a login": "password: madeup",
    "a conversation": "cmsg_000000MADEUP",
    "an internal note": "Approved on a decision card. Claude filled in the draft.",
    "who allowed it": "Allowed to run by Zaphira Quillfeather, 1999-12-31.",
    "private evaluation material": "~/Auditor-Private/labels-final.json",
}


@pytest.mark.parametrize("kind", PRIVATE)
def test_the_privacy_check_sees_each_kind(kind):
    assert kind in private_in(f"<p>{MADE_UP[kind]}</p>")
    assert kind in private_in(f"<!-- {escape(MADE_UP[kind])} -->")
    assert kind in private_in(
        f'<a href="https://example.org" title="{escape(MADE_UP[kind])}">x</a>'
    )


def test_nothing_private_is_in_the_pages(pages):
    for name, text in pages.items():
        assert not private_in(text), name


class Parts(HTMLParser):
    """Every attribute, comment and link of a page."""

    def __init__(self, text):
        super().__init__()
        self.names, self.links, self.comments = set(), set(), []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.names |= {name for name, _ in attrs}
        self.links |= {value for name, value in attrs if name == "href"}

    def handle_comment(self, data):
        self.comments.append(data)


def test_a_page_has_no_place_to_hide_something(pages):
    known = {"lang", "charset", "name", "content", "http-equiv", "href", "id", "class", "scope"}
    known |= {"property", "rel", "type", "as", "crossorigin", "aria-label", "aria-current"}
    known |= {"aria-hidden"}
    first = {"checked", "for", "controls", "playsinline", "preload", "width", "height", "poster"}
    first |= {"src", "kind", "srclang", "label"}
    for name, text in pages.items():
        parts = Parts(text)
        assert parts.names <= known | {"data-name"} | (first if name == "index.html" else set()), (
            name
        )
        assert not parts.comments, name
        if name[:-5] in OURS:
            assert all(
                f'<th scope="col">{cell}</th>' in text
                for cell in re.findall(r'data-name="([^"]*)"', text)
            )
            continue
        assert set(re.findall(r'data-name="([^"]*)"', text)) <= {
            *("Case", "Replay verdict", "Original", "Control", "Field removal", "Human review"),
            *("Step", "Result", "Times the field was found", "What it shows", "Where to check it"),
        }


def test_every_outside_link_goes_to_a_listed_public_place(pages):
    known = {
        "https://docs.github.com/en/rest/about-the-rest-api/breaking-changes",
        "https://docs.astral.sh/uv/getting-started/installation/",
        "https://ollama.com",
        "https://api-migration-test-auditor-demo.vercel.app/",
    }
    for text in pages.values():
        for link in Parts(text).links - known:
            if link.startswith("https://") and not link.startswith(
                "https://api-migration-test-auditor.vercel.app/"
            ):
                _, _, host, owner, name, *_ = link.split("/")
                assert host in ("github.com", "raw.githubusercontent.com"), link
                assert f"github.com/{owner}/{name}" in SHOWN, link


def test_no_word_of_the_saved_approvals_is_in_the_pages(site, pages):
    files = sorted((site.EVALUATION / "audits").rglob("approval.json"))
    assert len(files) == 7
    for file in files:
        approval = json.loads(file.read_text())
        for text in pages.values():
            # The footer names the owner, who is also the one who approved the saved replays.
            assert approval["reviewer"] not in text.replace(
                "A personal project by Panvee Naidu.", ""
            )
            assert approval["note"] not in unescape(text)
    shown = [text.count("Execution approved before replay.") for text in pages.values()]
    assert sum(shown) == 7
    assert sum(map(bool, shown)) == 5


def test_a_made_up_private_approval_and_review_stay_private(site, tmp_path, monkeypatch):
    """Whoever approves or reviews a case later, and whatever they write, it is not published."""
    copy = tmp_path / "evaluation"
    for folder in ("audits", "results", "explanations"):
        shutil.copytree(site.EVALUATION / folder, copy / folder)
    who, day, why = "Zaphira Quillfeather", "1999-12-31", " ".join(MADE_UP.values())
    files = sorted((copy / "audits").rglob("approval.json"))
    for file in files:
        told = {"reviewer": who, "approved": day, "note": why, "minutes": 4321}
        file.write_text(json.dumps(json.loads(file.read_text()) | told))
    before = {file: file.read_bytes() for file in copy.rglob("*") if file.is_file()}
    monkeypatch.setattr(site, "EVALUATION", copy)
    review = Review(reviewer=who, reviewed=date.fromisoformat(day), verdict="not_a_bug", basis=why)

    public = dict(site.build())
    for name, page in site.PAGES.items():
        cases, waiting, project = site.read_page(page)
        assert who not in repr(cases)
        assert why not in repr(cases)
        # Even if someone hands the full text to the public page, it does not come through.
        full = [
            replace(
                case,
                approval=f"Allowed to run by {who}, {day}. {why}",
                finding=case.finding.model_copy(update={"review": review}),
            )
            for case in cases
        ]
        public[f"{name} with everything"] = render(full, waiting, project, public=True)
        for case in full:
            private = unescape(render([case]))
            assert f"Allowed to run by {who}, {day}. {why}" in private
            assert f"Not a bug ({who}, {day}). {why}" in private
    for name, text in public.items():
        for text_as_written in (text, unescape(text)):
            for part in (*who.split(), day, "4321", why, *MADE_UP.values()):
                assert part not in text_as_written, name
        assert not private_in(text), name
    page = public["croft-before with everything"]
    assert "Execution approved before replay." in page
    assert page.count("Not a bug") == 2  # The conclusion itself may be shown.
    assert "Execution approved before replay." in public["croft-before.html"]
    assert before == {file: file.read_bytes() for file in copy.rglob("*") if file.is_file()}


def test_the_private_report_keeps_who_allowed_it_and_why(site):
    file = site.EVALUATION / "audits/croft-broken/cases" / site.CROFT / "approval.json"
    made_up = {"reviewer": "Zaphira Quillfeather", "note": "Told in a private talk."}
    approval = Approval.model_validate_json(json.dumps(json.loads(file.read_text()) | made_up))
    words = allowed(approval)
    assert words == "Allowed to run by Zaphira Quillfeather, 2026-12-23. Told in a private talk."


def test_the_command_writes_the_pages(site, tmp_path, capsys):
    assert site.main(["--out", str(tmp_path / "site")]) == 0
    assert len(list((tmp_path / "site").glob("*.html"))) == 14
    assert (tmp_path / "site/site.css").is_file()
    assert (tmp_path / "site/fonts/archivo.woff2").is_file()
    assert "sitemap.xml" in (tmp_path / "site/robots.txt").read_text()
    sitemap = (tmp_path / "site/sitemap.xml").read_text()
    listed = re.findall(
        r"<loc>https://api-migration-test-auditor\.vercel\.app/(.*?)</loc>", sitemap
    )
    built = {file.name for file in (tmp_path / "site").glob("*.html")}
    assert {name or "index.html" for name in listed} == built - {"404.html"}
    assert site.main(["--out", str(tmp_path / "site")]) == 0
    assert "index.html" in capsys.readouterr().out


def test_an_old_page_in_the_folder_stops_the_build(site, tmp_path, capsys):
    (tmp_path / "removed-project.html").write_text("old")
    assert site.main(["--out", str(tmp_path)]) == 1
    assert "removed-project.html" in capsys.readouterr().err
    assert len(list(tmp_path.iterdir())) == 1


def test_the_removed_pages_are_not_built_or_linked(pages):
    for name, text in pages.items():
        assert name not in ("plan.html", "decisions.html")
        assert not re.search(r'href="[^"]*(plan|decisions)\.html', text), name


def test_the_missing_page_works_at_any_address(pages):
    # A relative link would break for an address inside a folder.
    for link in re.findall(r'(?:href|src)="([^"]+)"', pages["404.html"]):
        assert link.startswith(("/", "#", "https://")), link


def test_there_is_no_github_link_before_the_code_is_public(site, pages):
    assert site.REPOSITORY == ""
    text = "".join(pages.values())
    assert "panvenaidu" not in text
    assert '">GitHub</a>' not in text
    assert "The source code is not public yet." in pages["get-started.html"]


def test_one_setting_switches_the_github_links_on(site, monkeypatch):
    address = "https://github.com/example/auditor"
    monkeypatch.setattr(site, "REPOSITORY", address)
    public = dict(site.build())
    assert f'<a href="{address}">GitHub</a>' in public["results.html"]
    assert "View on GitHub" in public["index.html"]
    assert f"uv tool install git+{address}" in public["get-started.html"]
    assert f"git clone {address}\ncd auditor\n" in public["get-started.html"]
    assert "not public yet" not in "".join(public.values())


def test_the_host_sends_the_security_headers(site):
    config = json.loads((site.HERE / "vercel.json").read_text())
    (rule,) = config["headers"]
    assert rule["source"] == "/(.*)"
    assert {header["key"]: header["value"] for header in rule["headers"]} == {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
    }
    assert config["outputDirectory"] == "public"


def test_public_links_are_opt_in_for_each_build(site, tmp_path):
    public, preview = tmp_path / "public", tmp_path / "preview"
    assert site.main(["--public-code", "--out", str(public)]) == 0
    assert site.main(["--out", str(preview)]) == 0
    address = "https://github.com/panvenaidu/API-Migration-Test-Auditor"
    assert f"uv tool install git+{address}" in (public / "get-started.html").read_text()
    assert address in (public / "croft-before.html").read_text()
    assert not any(address in page.read_text() for page in preview.glob("*.html"))


def test_a_stray_file_or_link_stops_the_website_build(site, tmp_path):
    out = tmp_path / "site"
    out.mkdir()
    extra = out / ".env"
    extra.write_text("example")
    assert site.main(["--out", str(out)]) == 1
    extra.unlink()
    (out / "site.css").symlink_to(tmp_path / "outside")
    assert site.main(["--out", str(out)]) == 1
    assert not (tmp_path / "outside").exists()
