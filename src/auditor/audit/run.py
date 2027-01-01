"""The audit, approve and review commands. They call the other modules in order and decide nothing."""

import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from http.client import HTTPException
from itertools import pairwise
from pathlib import Path
from urllib.parse import quote

from auditor.archives import sha256
from auditor.audit.draft import UNSUPPORTED, spot
from auditor.audit.suggest import Unit, doubts, trail
from auditor.audit.workspace import Approval, AuditError, Workspace, save, write
from auditor.discover.detector import INCOMPLETE, incomplete
from auditor.evidence import local_model
from auditor.evidence.explain import gather, lines, template, the_field
from auditor.evidence.notes import saved_notes
from auditor.records import Candidate, Evidence, Finding, Review, load_record
from auditor.replay.case import Step
from auditor.replay.runner import HELPERS, UNREAD, replay
from auditor.reports.load import RAN, CaseResult, Line, ProjectSummary, Suspected
from auditor.reports.page import REVIEWS, render
from auditor.terminal import one_line, printable

DONE, FAILED, WAITING = 0, 1, 3
"""Exit codes. 3 means that a person has something to fill in or approve. An audit that has nothing
left to do, but did not read every file, ends with INCOMPLETE."""

WORDS = {
    "replay_failed": "failure shown",
    "no_regression_observed": "no problem seen",
    "inconclusive": "inconclusive",
    "unsupported": "not supported",
}


OUTDATED = (
    "This result was made with an older version of our helper files. Replay it with --again "
    "before you rely on it."
)

CHANGED = (
    "Something changed during this audit, so the result belongs to the earlier approval and is not "
    "shown. If a person approved the change, run the audit again."
)
EARLIER = " The earlier result belongs to the previous approval, so it is not shown."


def audit(
    folder: Path,
    rules_folder: Path,
    repository: str | None = None,
    commit: str | None = None,
    archive: Path | None = None,
    repeat: int = 3,
    again: bool = False,
    explain_with_ai: bool = False,
) -> int:
    """Go as far as possible: find, draft, replay what is approved, and write the report."""
    try:
        work = Workspace(folder, rules_folder)
        if not work.started:
            if not (repository and commit):
                raise AuditError(f"{folder}: a new audit needs --repository and --commit")
            work.make(repository)
        with work.claimed():
            # Another audit may have started this one a moment ago. Then it is not new any more.
            if not work.started:
                work.start(repository, commit, archive)
            record = work.audit()
            unread_files = work.skipped()
            work.restore(record.source)
            if repository not in (None, record.repository) or commit not in (None, record.commit):
                raise AuditError(f"{folder}: holds another project or commit. Use a new folder")
            if archive and sha256(archive) != record.source.sha256:
                raise AuditError(f"{folder}: holds another archive. Use a new folder")
            candidates = work.candidates()
            finished: list[CaseResult] = []
            waiting: list[Suspected] = []
            broken = False
            for name in [candidate.id for candidate in candidates]:
                with work.frozen(name) as fixed:
                    # From here on, only the copy counts, so the candidate comes from there, too.
                    candidate = fixed.candidate(name)
                    rule = fixed.rules[candidate.rule_id]
                    if fixed.draft(name).adapter is None:
                        waiting.append(Suspected(candidate, rule, UNSUPPORTED, supported=False))
                        continue
                    reason, trouble = advance(fixed, candidate, repeat, again)
                    broken = broken or trouble is not None
                    if reason is None:
                        found = result(fixed, candidate, explain_with_ai)
                        finished.append(with_trouble(found, trouble))
                    else:
                        waiting.append(Suspected(candidate, rule, reason))
            project = ProjectSummary(
                record.repository,
                record.commit,
                record.files_read,
                record.files_skipped,
                list(work.rules.values()),
                unread_files,
            )
            page = folder / "report.html"
            # The cases took time, and a person may change or approve something meanwhile. So the last
            # step before the report asks for every result again if it still belongs to its approval.
            with work.publishing():
                now = Workspace(folder, rules_folder)
                now.audit()
                for case in [case for case in finished if not now.still_holds(case)]:
                    finished.remove(case)
                    waiting.append(Suspected(case.candidate, case.rule, CHANGED))
                write(page, render(finished, waiting, project))
    except (OSError, ValueError) as error:
        print(printable(str(error)), file=sys.stderr)
        return FAILED
    unread = False
    for case in finished:
        print(f"{case.candidate.id}: {WORDS[case.finding.observation]}")
        if case.warning:
            print(f"  {one_line(case.warning)}")
        if case.finding.review:
            print(
                f"  {case.finding.review.reviewer} reviewed it: {REVIEWS[case.finding.review.verdict]}"
            )
        elif work.review_file(case.candidate.id).exists():
            print("  The result changed after its review, so a person must review it again.")
        if any(run.detail == UNREAD for run in case.runs):
            unread = True
            print(f"  The test failed without the field. Read {work.results(case.candidate.id)}/")
            print(
                "  omit-1.log, copy the reason into reviewed_failure in the draft, approve again."
            )
    for item in waiting:
        state = "suspected" if item.supported else "not supported"
        print(f"{item.candidate.id}: {state}. {one_line(item.reason)}")
    if not candidates:
        where = " in the files that were read" if record.files_skipped else ""
        print(
            f"No outdated fake answer found{where}, so nothing ran. This does not prove the app safe."
        )
    if record.files_skipped:
        print("\n".join(incomplete(record.files_read, record.files_skipped, unread_files)))
    print(f"report: {page}")
    if broken:
        return FAILED
    if unread or any(item.supported for item in waiting):
        return WAITING
    return INCOMPLETE if record.files_skipped else DONE


def advance(
    fixed: Workspace, candidate: Candidate, repeat: int, again: bool
) -> tuple[str | None, str | None]:
    """Take one candidate as far as it may go. Returns why it has no result, or None, and what went
    wrong if the tool or the setup failed. With an earlier result, only the second one is set.

    fixed is a copy of what a person approved. All checks and the replay use that copy only.
    """
    name = candidate.id
    earlier = EARLIER if fixed.results(name).exists() else ""
    if blanks := fixed.draft(name).blanks():
        return f"A person must fill in: {', '.join(blanks)}.{earlier}", None
    if fixed.valid_approval(name) is None:
        if fixed.approval_file(name).exists():
            again_please = "Something changed after the approval. A person must approve it again."
            return again_please + earlier, None
        return "Waiting for a person's approval to run it." + earlier, None
    runs = len(list(fixed.results(name).glob("run-*.json")))
    done = fixed.finished(name)
    if done and runs == 3 * repeat and not again:
        return None, None
    try:
        run_case(fixed, candidate, repeat, whole=done)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        # The tool or the setup failed. That says nothing about the test, so it is no finding.
        why = str(error).strip() or type(error).__name__
        why = f"It could not be run: {why.splitlines()[0]}"
        # An earlier result of the same approval was not touched, so the report keeps it.
        return (None if done else why + earlier), why
    return None, None


def with_trouble(found: CaseResult, trouble: str | None) -> CaseResult:
    """The earlier result, with the reason why the new replay did not replace it."""
    if trouble is None:
        return found
    said = f"This is the earlier result, because the new replay failed. {trouble}"
    return replace(found, warning=" ".join(filter(None, [said, found.warning])))


def run_case(fixed: Workspace, candidate: Candidate, repeat: int, whole: bool = False) -> None:
    """Replay what the copy holds, and save the approval that allowed it beside the results.

    whole says that there is an earlier result of the same approval. Then a replay in which an
    attempt did not come to an end counts as failed, and does not replace it.
    """
    name = candidate.id
    case = fixed.case(candidate)
    steps = connect(fixed, candidate, case.steps[0])
    if not (shutil.which("docker") and shutil.which("uv")):
        raise RuntimeError("replay needs Docker and uv")
    # The runner looks for the requirements file beside the case folders.
    file = fixed.draft_file(name).with_name("case.json")
    save(file, case)
    with fixed.new_results(name) as new:
        replay(file, new, repeat, {"base": fixed.archive}, whole)
        saved = load_record((new / "finding.json").read_bytes())
        save(new / "finding.json", with_evidence(candidate, case.steps[0], steps, saved))
        # Written last, so a replay that stopped halfway never counts.
        shutil.copyfile(fixed.approval_file(name), new / "approval.txt")


def connect(work: Workspace, candidate: Candidate, step: Step) -> list[Unit]:
    """The steps from the candidate's fake answer to the chosen test. Refuses any other test."""
    path, line = spot(candidate, "mock")
    with work.unpacked(work.audit().source) as (_, project):
        steps = trail(project, path, line, step.test_id)
        unclear = [] if steps else doubts(project, step.test_id)
    if steps is None:
        why = f" It cannot follow {'; '.join(unclear[:3])}." if unclear else ""
        raise AuditError(
            f"{step.test_id}: as far as this tool can follow it, nothing in the code connects this "
            f"test to the fake answer at {path}, line {line}.{why} That does not prove that the "
            "test never uses it. Pick one of test_choices"
        )
    return steps


def with_evidence(candidate: Candidate, step: Step, steps: list[Unit], finding: Finding) -> Finding:
    """Link the test that ran, and how it gets a fake answer from another file.

    The observation is copied as it is.
    """

    def fact(claim: str, unit: Unit) -> Evidence:
        place = f"{candidate.commit}/{quote(unit.path)}#L{unit.first}"
        return Evidence(claim=claim, url=f"{candidate.repository.rstrip('/')}/blob/{place}")

    facts = [fact(RAN + step.test_id, steps[-1])]
    if steps[0].path != steps[-1].path:
        for before, after in pairwise(steps):
            # A method belongs to its class, so that step says nothing.
            if after.name != before.scope:
                place = "" if after.path == before.path else f" from {before.path}"
                facts.append(fact(f"{after.label} uses {before.label}{place}", after))
    return finding.model_copy(update={"evidence": [*finding.evidence, *facts]})


def result(work: Workspace, candidate: Candidate, ai: bool = False) -> CaseResult:
    found = work.saved_result(candidate.id)
    # The saved finding stays as the replay wrote it. Only the page gets the person's words.
    # Before `auditor review`, a person could only write them into the finding. Those still show,
    # unless there is a newer review with the command, even if that one is void.
    if work.review_file(candidate.id).exists():
        finding = found.finding.model_copy(update={"review": work.valid_review(found)})
        found = replace(found, finding=finding)
    approval = work.valid_approval(candidate.id)
    warning = OUTDATED if outdated(found) else None
    told = explanation(work, found, ai)
    return replace(found, approval=allowed(approval), warning=warning, explanation=told)


def allowed(approval: Approval) -> str:
    """Who allowed a test to run, in their own words. For the person's own report, not for a website."""
    who = f"Allowed to run by {approval.reviewer}, {approval.approved}."
    return " ".join(filter(None, [who, approval.note]))


def outdated(case: CaseResult) -> bool:
    """Whether our own files in the container were not the ones of today."""
    now = {name: sha256(file) for name, file in HELPERS.items()}
    return any(
        run.input_digests.get(name, now[name]) != now[name] for run in case.runs for name in now
    )


def explanation(work: Workspace, case: CaseResult, ai: bool) -> tuple[Line, ...]:
    """The text about one result. Any problem here leaves less text, and never touches the result."""
    try:
        with work.unpacked(work.audit().source) as (root, _):
            items = gather(
                case, saved_notes(), lambda path: (root / path).read_text(encoding="utf-8-sig")
            )
        told = template(case, items)
    except (OSError, ValueError) as error:
        print(f"{case.candidate.id}: no explanation, because {error}", file=sys.stderr)
        return ()
    app = next((item for item in items if item.key == "app"), None)
    if not ai or app is None:
        return lines(told, items)
    try:
        written = local_model.describe(the_field(case.rule), app)
    except (OSError, HTTPException, ValueError, LookupError, TypeError) as error:
        # Ollama can be missing, stop halfway or answer something else than its usual shape.
        print(f"{case.candidate.id}: no AI text, because {error}", file=sys.stderr)
        return lines(told, items)
    longer = local_model.add(told, written, items)
    if longer == told:
        print(f"{case.candidate.id}: the AI text failed the check and is left out", file=sys.stderr)
    return lines(longer, items, written, local_model.MODEL)


def approve(
    folder: Path,
    rules_folder: Path,
    candidate_id: str,
    reviewer: str,
    minutes: float | None = None,
    note: str | None = None,
    say: Callable[[str], None] = print,
) -> int:
    """Record that a person read one draft and allows it to run."""
    try:
        work = Workspace(folder, rules_folder)
        if not work.started:
            raise AuditError(f"{folder}: not an audit")
        work.candidate(candidate_id)  # Refuses an unknown name with a clear message.
        work.restore(work.audit().source)
        with work.frozen(candidate_id) as fixed:
            candidate = fixed.candidate(candidate_id)
            case = fixed.case(candidate)
            connect(fixed, candidate, case.steps[0])
            approval: Approval = fixed.approval_for(candidate_id, reviewer, minutes, note)
        with work.publishing():
            save(work.approval_file(candidate_id), approval)
    except (OSError, ValueError) as error:
        print(printable(str(error)), file=sys.stderr)
        return FAILED
    say(f"{reviewer} allows this test to run in an isolated container:")
    say(f"  {one_line(case.steps[0].test_id)}")
    say(f"  from {case.sources['base'].url}")
    say("Any later change to the draft, the project or the packages makes this void.")
    return DONE


def review(folder: Path, rules_folder: Path, candidate_id: str, given: Review) -> int:
    """Record what a person concluded about one result, after checking the app's code."""
    try:
        work = Workspace(folder, rules_folder)
        if not work.started:
            raise AuditError(f"{folder}: not an audit")
        with work.claimed(), work.publishing():
            work.candidate(candidate_id)  # Refuses an unknown name with a clear message.
            work.restore(work.audit().source)
            with work.frozen(candidate_id) as fixed:
                if not fixed.finished(candidate_id):
                    raise AuditError(
                        f"{candidate_id}: has no result to review. Run `auditor audit` first"
                    )
                reviewed = fixed.review_for(fixed.saved_result(candidate_id), given)
            save(work.review_file(candidate_id), reviewed)
    except (OSError, ValueError) as error:
        print(printable(str(error)), file=sys.stderr)
        return FAILED
    print(f"{given.reviewer} reviewed {candidate_id}: {REVIEWS[given.verdict]}")
    print("Run `auditor audit` again to put it in the report. The replay's own answer stays.")
    return DONE
