import re
import shutil
from datetime import date
from pathlib import Path

import pytest

from auditor import cli
from auditor.discover.detector import LESS_LIKELY
from auditor.records import Review
from auditor.reports.load import ProjectSummary, ReportError, Suspected, load
from auditor.reports.page import VERDICTS, render

ROOT = Path(__file__).parents[1]
SAVED = ROOT / "evaluation/results/replay"
EXAMPLES = ROOT / "examples"
RULES = ROOT / "rules/github"
FOUR = [
    "arsi-native-merge",
    "bolens-codeql-publish",
    "croft-release-label",
    "plotroom-483-webhook-read",
]


@pytest.fixture
def results(tmp_path):
    """A copy of one saved case that a test may damage."""
    return Path(shutil.copytree(SAVED / "croft-release-label", tmp_path / "results"))


@pytest.fixture
def croft(results):
    return load(results, EXAMPLES, RULES)[0]


def with_finding(case, **changes):
    finding = case.finding.model_copy(update=changes)
    return type(case)(finding, case.runs, case.candidate, case.rule)


def test_the_four_saved_cases_render(tmp_path):
    out = tmp_path / "new" / "report.html"
    args = ["report", str(SAVED), "--candidates", str(EXAMPLES), "--rules", str(RULES)]
    assert cli.main([*args, "--out", str(out)]) == 0
    page = out.read_text(encoding="utf-8")
    assert re.findall(r"<h2>([a-z0-9-]+)</h2>", page) == FOUR
    assert page.count('<p>Replay verdict: <strong class="bad">Failure shown</strong></p>') == 4
    assert page.count("<p>Human review: Not done yet</p>") == 4


def test_every_saved_case_ran_nine_times():
    cases = load(SAVED, EXAMPLES, RULES)
    assert [len(case.runs) for case in cases] == [9, 9, 9, 9]


def test_counts_message_and_evidence_are_shown(croft):
    page = render([croft])
    assert "<div>Passed 3 of 3</div>" in page
    assert "<div>Failed 3 of 3</div>" in page
    assert "release_now=false" in page
    assert f"{croft.candidate.commit}/scripts/release_now.py#L201" in page
    assert croft.rule.citation.source_url in page
    assert "Not recorded" not in page


def test_missing_evidence_is_said_not_hidden():
    plotroom = load(SAVED / "plotroom-483", EXAMPLES, RULES)
    # Its candidate names neither the version line nor the line that reads the field.
    assert render(plotroom).count("Not recorded") == 2


@pytest.mark.parametrize("observation", VERDICTS)
def test_the_verdict_is_copied_even_when_the_runs_look_different(croft, observation):
    page = render([with_finding(croft, observation=observation)])
    shown = re.findall(r"Replay verdict: <strong[^>]*>([^<]+)", page)
    assert shown == [VERDICTS[observation][0]]


def test_only_a_person_confirms_a_bug(croft):
    assert "Confirmed" not in render([croft])
    review = Review(
        reviewer="A <b>person</b>",
        reviewed=date(2026, 12, 23),
        verdict="confirmed_current_bug",
        basis="Read the fix.",
    )
    page = render([with_finding(croft, review=review)])
    assert "Confirmed: a bug today (A &lt;b&gt;person&lt;/b&gt;, 2026-12-23). Read the fix." in page


def test_text_from_other_projects_cannot_become_html(croft):
    bad = "<script>alert(1)</script>"
    runs = [run.model_copy(update={"detail": bad}) for run in croft.runs]
    spot = croft.candidate.locations[0].model_copy(update={"path": f'x" onclick="{bad}'})
    candidate = croft.candidate.model_copy(
        update={"test_id": bad, "reasons": [bad], "locations": [spot]}
    )
    page = render([type(croft)(croft.finding, runs, candidate, croft.rule)])
    assert "<script" not in page
    assert '" onclick="' not in page


def refused(results, text):
    with pytest.raises(ReportError, match=text):
        load(results, EXAMPLES, RULES)


def test_refuses_a_finding_with_a_missing_run(results):
    (results / "run-change-2.json").unlink()
    refused(results, "needs croft-release-label-linux-change-2")


def test_refuses_a_run_that_no_finding_uses(results):
    text = (results / "run-change-3.json").read_text().replace("change-3", "change-4")
    (results / "run-change-4.json").write_text(text)
    refused(results, "no finding uses these runs: croft-release-label-linux-change-4")


def test_refuses_two_records_with_one_id(results):
    shutil.copy(results / "run-change-1.json", results / "copy.json")
    refused(results, "two run records")


def test_refuses_runs_of_another_case(results):
    file = results / "run-control-1.json"
    text = file.read_text().replace('"candidate_id": "croft', '"candidate_id": "other')
    file.write_text(text)
    refused(results, "uses runs of another case")


def test_refuses_an_unknown_candidate(results, tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(ReportError, match="needs croft-release-label"):
        load(results, tmp_path / "empty", RULES)


def test_a_bad_folder_gives_an_error_and_no_page(tmp_path, capsys):
    out = tmp_path / "report.html"
    (tmp_path / "empty").mkdir()
    for folder in ("missing", "empty"):
        assert cli.main(["report", str(tmp_path / folder), "--out", str(out)]) == 1
    assert "no findings" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize(("arm", "step"), [("original", 1), ("control", 2), ("change", 3)])
def test_the_reason_is_shown_whichever_step_went_wrong(croft, arm, step):
    runs = [
        run.model_copy(update={"outcome": "error", "detail": "no matching field"})
        if run.arm == arm
        else run.model_copy(update={"detail": None})
        for run in croft.runs
    ]
    page = render([type(croft)(croft.finding, runs, croft.candidate, croft.rule)])
    assert f"<p>What was recorded in step {step}:</p><pre>no matching field</pre>" in page
    assert page.count("What was recorded") == 1


def test_a_slash_after_the_repository_does_not_break_links(croft):
    url = croft.candidate.repository
    candidate = croft.candidate.model_copy(update={"repository": f"{url}/"})
    page = render([type(croft)(croft.finding, croft.runs, candidate, croft.rule)])
    assert f"{url}/blob/" in page
    assert "//blob/" not in page


def test_refuses_two_findings_that_share_runs(results):
    text = (results / "finding.json").read_text().replace("linux-finding", "second-finding")
    (results / "second.json").write_text(text)
    refused(results, "listed more than once: croft-release-label-linux-change-1")


def test_refuses_a_finding_that_lists_a_run_twice(results):
    file = results / "finding.json"
    file.write_text(file.read_text().replace("linux-change-2", "linux-change-1"))
    refused(results, "listed more than once: croft-release-label-linux-change-1")


def test_an_unknown_app_version_is_said_plainly(croft):
    candidate = croft.candidate.model_copy(update={"observed_version": None})
    page = render([type(croft)(croft.finding, croft.runs, candidate, croft.rule)])
    assert "Which API version the app asks for is not known." in page
    assert "asks for API version" not in page


def test_files_that_could_not_be_read_are_folded_and_listed_once(croft):
    gaps = ["Read without running.", "Skipped a.py: bad.", "Skipped <b>.py: bad."]
    candidate = croft.candidate.model_copy(update={"coverage_gaps": gaps})
    case = type(croft)(croft.finding, croft.runs, candidate, croft.rule)
    alone = render([case])
    assert "<details><summary>2 files could not be read</summary>" in alone
    assert "Skipped &lt;b&gt;.py: bad." in alone
    project = ProjectSummary("https://github.com/a/b", "0" * 40, 9, 2, [croft.rule])
    page = render([case, case], project=project)
    assert page.count("<details>") == page.count("Skipped a.py: bad.") == 1
    assert page.count("Read without running.") == 2


def test_less_likely_candidates_have_their_own_group_after_the_others(croft):
    doubtful = croft.candidate.model_copy(
        update={"id": "doubtful", "reasons": [f"{LESS_LIKELY} no imports connect them."]}
    )
    waiting = [
        Suspected(doubtful, croft.rule, "Waiting."),
        Suspected(croft.candidate, croft.rule, "No approval."),
    ]
    page = render([], waiting)
    places = [
        page.index(text)
        for text in (
            "<h2>Suspected, not tested</h2>",
            croft.candidate.id,
            "<h2>Less likely, not tested</h2>",
            "This order is unproven",
            "doubtful",
        )
    ]
    assert places == sorted(places)
