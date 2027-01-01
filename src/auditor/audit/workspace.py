"""The files of one audit, and what each candidate is waiting for. Runs nothing.

audit.json              the project, its archive digest and the rules used
scan.json               how much of the project was read, and what was skipped
source.tar.gz           the exact archive that was read and that will run
candidates/<id>.json    what static reading found
cases/<id>/draft.json   what a person completes
cases/<id>/approval.json
cases/<id>/review.json  what a person concluded from the result
results/<id>/           runs, finding, logs and the case that ran
report.html
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Self

from pydantic import BeforeValidator, Field, ValidationError
from pydantic_core import InitErrorDetails

try:
    import fcntl
except ImportError:  # Windows has no such locks. There, two audits at once are not noticed.
    fcntl = None

from auditor import archives, shipped
from auditor.audit.draft import REQUIREMENTS, Draft, build_case, spot, write_draft
from auditor.discover.detector import (
    SCAN_SECONDS,
    Project,
    Scan,
    detect,
    is_less_likely,
    load_rules,
    outside_links,
    read_project,
    repository_name,
    scan_of,
)
from auditor.records import (
    Candidate,
    Commit,
    Finding,
    Id,
    Model,
    Review,
    Rule,
    Run,
    Sha256,
    Text,
    Url,
    load_record,
)
from auditor.replay import case as cases
from auditor.replay.case import Case, Source
from auditor.reports.load import CaseResult, load, read
from auditor.terminal import printable


class AuditError(ValueError):
    """The audit cannot go on. The message says what to do."""


class Audit(Model):
    repository: Url
    commit: Commit
    source: Source
    rules: dict[Id, Sha256]
    files_read: int
    files_skipped: int


def below_zero(number: str) -> bool:
    """Whether a number is negative as it is written. A float rounds -1e-999 to zero. The exponent
    never changes the sign, and can be too long for Decimal, so it is left out."""
    return Decimal(re.split("[eE]", number)[0]) < 0


def plain_number(value: object) -> object:
    """Pydantic would turn a Decimal or a Fraction into a float before it looks at the sign."""
    if value is not None and not isinstance(value, int | float):
        raise ValueError("must be an int or a float")
    return value


class Approval(Model):
    """A person's permission to run one exact draft. Any later change makes it void."""

    candidate_id: Id
    reviewer: Text
    approved: date
    minutes: Annotated[
        Annotated[float, Field(ge=0, allow_inf_nan=False)] | None, BeforeValidator(plain_number)
    ]
    """How long the person needed for this case, to measure the manual work."""
    note: Text | None
    """How the permission was given, when the person did not run the command themselves."""
    draft_sha256: Sha256
    source_sha256: Sha256
    requirements_sha256: Sha256 | None
    """Of the package list that the draft names. Null when the project's uv.lock is used, because
    the archive's digest covers that one."""
    candidate_sha256: Sha256 | None = None
    """The candidate names the rule and the code lines in the report. Null only in an approval from
    before 26 December 2026. There, the candidate's id still fixes the project and the rule."""

    @classmethod
    def model_validate_json(cls, json_data: str | bytes | bytearray, **options: Any) -> Self:
        """Read a saved approval. Pydantic makes a float of the minutes before it checks them, so it
        takes -1e-999 for zero. The number is checked here once more, as it is written."""
        approval = super().model_validate_json(json_data, **options)
        if json.loads(json_data, parse_float=below_zero)["minutes"] is True:
            wrong = InitErrorDetails(
                type="greater_than_equal", loc=("minutes",), input=approval.minutes, ctx={"ge": 0}
            )
            raise ValidationError.from_exception_data(cls.__name__, [wrong])
        return approval


class SavedReview(Model):
    """A person's conclusion about one exact result. It stays apart from what the runs show, so
    a new replay cannot delete it, and a different result makes it void."""

    candidate_id: Id
    review: Review
    draft_sha256: Sha256
    result_sha256: Sha256
    """Of the finding and its runs, without how long each run took."""


def archive_url(repository: str, commit: str) -> str:
    pattern = r"https://github\.com/([\w-]+)/([\w.-]+?)(?:\.git)?/?"
    match = re.fullmatch(pattern, repository, re.ASCII)
    if not match or match[2].lower().replace(".git", "") in {"", ".", ".."}:
        raise AuditError(f"{repository}: only https://github.com/<owner>/<name> is supported")
    return f"https://codeload.github.com/{match[1]}/{match[2]}/tar.gz/{commit}"


def save(path: Path, record: Model) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write(path, record.model_dump_json(indent=2) + "\n")


def write(path: Path, text: str) -> None:
    """Replace a file in one step, so nobody ever reads half of it and a crash keeps the old one."""
    new = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        new.write_text(text, encoding="utf-8")
        new.replace(path)
    finally:
        new.unlink(missing_ok=True)


@contextmanager
def locked(folder: Path, busy: str | None = None) -> Iterator[None]:
    """Lock a folder. With a text, it does not wait for whoever has the lock, but gives that text.
    The system frees the lock when a process ends. On Windows, nothing is locked."""
    if fcntl is None:
        yield
        return
    opened = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(opened, fcntl.LOCK_EX | (fcntl.LOCK_NB if busy else 0))
            # A failed start removes its folder. Then we hold the lock of a folder that is gone, and
            # the next audit can already work in a new one with the same name.
            same = os.path.samestat(os.fstat(opened), folder.stat())
        except (BlockingIOError, FileNotFoundError):
            same = False
        if not same:
            raise AuditError(busy or f"{folder}: was replaced by another audit. Run this again")
        yield
    finally:
        os.close(opened)


def warn(text: str) -> None:
    print(printable(text), file=sys.stderr)


def digest_rules(rules: list[Rule]) -> dict[str, str]:
    return {rule.id: hashlib.sha256(rule.model_dump_json().encode()).hexdigest() for rule in rules}


def digest_result(case: CaseResult) -> str:
    """Different runs, projects or packages can end in the same finding, so the runs count too.

    Takes the records that the report shows, so nothing on the page can stay outside a review.
    """
    runs = sorted(case.runs, key=lambda run: run.id)
    parts = [run.model_dump_json(exclude={"duration_seconds"}) for run in runs]
    parts.append(case.finding.model_dump_json(exclude={"review"}))
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def is_about(draft: Draft, candidate: Candidate) -> bool:
    """Whether the draft changes the fake answer that the candidate and the report point at."""
    return (draft.fake_file, draft.fake_line) == spot(candidate, "mock")


def is_named_right(candidate: Candidate, name: str) -> bool:
    """Whether a candidate has this id, and the id fits its project and rule."""
    start = f"{repository_name(candidate.repository)}-{candidate.rule_id}"
    return candidate.id == name and name.rpartition("-")[0] == start


def read_candidate(file: Path, audit: Audit) -> Candidate:
    """The candidate in a file, if it belongs to this audit and has the id of the file's name."""
    record = load_record(file.read_bytes())
    if not isinstance(record, Candidate) or not is_named_right(record, file.stem):
        raise AuditError(f"{file}: not the candidate its name says")
    if (record.repository, record.commit) != (audit.repository, audit.commit):
        raise AuditError(f"{file}: belongs to another project or commit than this audit")
    return record


class Workspace:
    def __init__(self, folder: Path, rules_folder: Path) -> None:
        self.folder = folder
        self.rules_folder = rules_folder
        self.archive = folder / "source.tar.gz"
        self.requirements = folder / "cases" / REQUIREMENTS
        self.results_folder = folder / "results"
        self.made = False
        """Whether this audit made its folder. Only then may a failed start remove it."""
        self.rules = {rule.id: rule for rule in load_rules(rules_folder)}

    @property
    def started(self) -> bool:
        return (self.folder / "audit.json").exists()

    # Step 1. Get the project, find candidates and write drafts.

    def make(self, repository: str) -> None:
        """Make the folder of a new audit, so that claimed() can lock it. Writes nothing into it."""
        archive_url(repository, "")  # Refuses a wrong address before anything is made.
        try:
            self.folder.mkdir(parents=True)
        except FileExistsError:
            return
        self.made = True

    def start(self, repository: str, commit: str, archive: Path | None) -> None:
        """Fill the empty folder. Only for the audit that claimed it, because a failed start takes
        its own files away again, and nobody else may have any there."""
        if any(self.folder.iterdir()):
            raise AuditError(f"{self.folder}: not empty, and not an audit")
        try:
            self.fill(archive_url(repository, commit), repository, commit, archive)
        except BaseException:
            self.archive.unlink(missing_ok=True)
            (self.folder / "audit.json").unlink(missing_ok=True)
            (self.folder / "scan.json").unlink(missing_ok=True)
            for name in ("candidates", "cases"):
                shutil.rmtree(self.folder / name, ignore_errors=True)
            # A folder that was there before stays, and so does one that is not empty.
            if self.made and not any(self.folder.iterdir()):
                self.folder.rmdir()
            raise

    def fill(self, url: str, repository: str, commit: str, archive: Path | None) -> None:
        if archive:
            archives.copy(archive, self.archive)
        else:
            archives.download(url, self.archive)
        source = Source(url=url, sha256=archives.sha256(self.archive))
        rules = list(self.rules.values())
        with self.unpacked(source, warn) as (root, project):
            deadline = archives.Deadline(SCAN_SECONDS, "the scan")
            for candidate in detect(project, rules, repository, commit, deadline):
                deadline.check()
                save(self.folder / "candidates" / f"{candidate.id}.json", candidate)
                draft = write_draft(project, root, candidate, self.rules[candidate.rule_id])
                save(self.draft_file(candidate.id), draft)
            self.requirements.parent.mkdir(exist_ok=True)
            shutil.copyfile(shipped.REQUIREMENTS, self.requirements)
            audit = Audit(
                repository=repository,
                commit=commit,
                source=source,
                rules=digest_rules(rules),
                files_read=len(project.files),
                files_skipped=len(project.skipped),
            )
            save(self.folder / "scan.json", scan_of(project))
        # Written last, so a half-made folder is never taken for an audit.
        save(self.folder / "audit.json", audit)

    def restore(self, source: Source) -> None:
        """Get the archive again when an audit was copied without it. The digest must match."""
        if not self.archive.exists():
            archives.download(source.url, self.archive, source.sha256)
        elif (actual := archives.sha256(self.archive)) != source.sha256:
            raise AuditError(f"{self.archive}: expected sha256 {source.sha256}, got {actual}")

    @contextmanager
    def unpacked(
        self, source: Source, say: Callable[[str], None] | None = None
    ) -> Iterator[tuple[Path, Project]]:
        with tempfile.TemporaryDirectory(prefix="auditor-") as scratch:
            left: list[str] = []
            root = cases.fetch("base", source, Path(scratch), self.archive, say, left)
            project = read_project(root)
            # Unpacking left these out, so reading cannot find them and they are added here.
            project.skipped = sorted([*project.skipped, *outside_links(root, left)])
            yield root, project

    def skipped(self) -> list[str]:
        """The files that were not read. Empty for an audit that did not record their names."""
        file = self.folder / "scan.json"
        if not file.exists():
            return []
        return Scan.model_validate_json(file.read_bytes()).skipped

    # Step 2. What a person decides.

    def audit(self) -> Audit:
        audit = Audit.model_validate_json((self.folder / "audit.json").read_bytes())
        # Rules added later do not matter here. The ones this audit used must be the same.
        self.rules = {name: rule for name, rule in self.rules.items() if name in audit.rules}
        if audit.rules != digest_rules(list(self.rules.values())):
            raise AuditError(f"{self.folder}: a rule changed since this audit began. Start again")
        return audit

    def candidates(self) -> list[Candidate]:
        audit = self.audit()
        files = (self.folder / "candidates").glob("*.json")
        found = [read_candidate(file, audit) for file in files]

        def order(candidate: Candidate) -> tuple[bool, str, int]:
            name, _, number = candidate.id.rpartition("-")
            return is_less_likely(candidate), name, int(number)

        return sorted(found, key=order)

    def candidate(self, candidate_id: str) -> Candidate:
        """Read one candidate. It does not read the others, so many of them stay fast."""
        file = self.candidate_file(candidate_id)
        # A name with a slash in it would reach outside the folder.
        if Path(candidate_id).name != candidate_id or not file.is_file():
            raise AuditError(f"{self.folder}: no candidate {candidate_id}")
        return read_candidate(file, self.audit())

    def candidate_file(self, candidate_id: str) -> Path:
        return self.folder / "candidates" / f"{candidate_id}.json"

    def draft_file(self, candidate_id: str) -> Path:
        return self.folder / "cases" / candidate_id / "draft.json"

    def approval_file(self, candidate_id: str) -> Path:
        return self.folder / "cases" / candidate_id / "approval.json"

    def review_file(self, candidate_id: str) -> Path:
        return self.folder / "cases" / candidate_id / "review.json"

    def results(self, candidate_id: str) -> Path:
        return self.results_folder / candidate_id

    def draft(self, candidate_id: str) -> Draft:
        draft = Draft.model_validate_json(self.draft_file(candidate_id).read_bytes())
        if draft.candidate_id != candidate_id:
            raise AuditError(f"{self.draft_file(candidate_id)}: belongs to {draft.candidate_id}")
        return draft

    def case(self, candidate: Candidate) -> Case:
        rule = self.rules[candidate.rule_id]
        draft = self.draft(candidate.id)
        path, line = spot(candidate, "mock")
        if not is_about(draft, candidate):
            raise AuditError(
                f"{candidate.id} is about the fake answer at {path}, line {line}, but its draft "
                f"names {draft.fake_file}, line {draft.fake_line}. Put the first one back, or "
                "use the candidate of the other one"
            )
        return build_case(draft, self.audit().source, rule)

    def approval_for(
        self, candidate_id: str, reviewer: str, minutes: float | None, note: str | None = None
    ) -> Approval:
        """Permission for the files exactly as they are now."""
        packages = self.draft(candidate_id).requirements
        return Approval(
            candidate_id=candidate_id,
            reviewer=reviewer,
            approved=date.today(),
            minutes=minutes,
            note=note,
            draft_sha256=archives.sha256(self.draft_file(candidate_id)),
            source_sha256=archives.sha256(self.archive),
            # The runner takes the same file, by its name in the draft.
            requirements_sha256=archives.sha256(self.folder / "cases" / packages)
            if packages
            else None,
            candidate_sha256=archives.sha256(self.candidate_file(candidate_id)),
        )

    def valid_approval(self, candidate_id: str) -> Approval | None:
        """The saved approval, or None when there is none or something changed after it.

        A draft about another fake answer than its candidate is never approved, also if an older
        version of the tool allowed it. That version also took the digest of the usual package list
        when the draft named another one, so then nobody approved the list that runs.
        """
        file = self.approval_file(candidate_id)
        if not file.exists():
            return None
        saved = Approval.model_validate_json(file.read_bytes())
        draft, older = self.draft(candidate_id), saved.candidate_sha256 is None
        if not is_about(draft, self.candidate(candidate_id)):
            return None
        if older and draft.requirements not in (None, REQUIREMENTS):
            return None
        try:
            now = self.approval_for(candidate_id, saved.reviewer, saved.minutes, saved.note)
        except FileNotFoundError:
            return None
        kept = {"approved": saved.approved}
        if older:
            kept["candidate_sha256"] = None
        same = saved == now.model_copy(update=kept)
        return saved if same else None

    # Step 3. Which results still belong to the approved draft.

    def finished(self, candidate_id: str) -> bool:
        """Results count only if they came from the approval that is valid now, and if every run
        used the archive and the packages that it covers."""
        approval = self.valid_approval(candidate_id)
        copy = self.results(candidate_id) / "approval.txt"
        if approval is None or not copy.exists():
            return False
        if copy.read_bytes() != self.approval_file(candidate_id).read_bytes():
            return False
        approved = {"base": approval.source_sha256}
        if approval.requirements_sha256:
            approved["requirements.txt"] = approval.requirements_sha256
        runs = read(self.results(candidate_id), Run)
        return bool(runs) and all(approved.items() <= run.input_digests.items() for run in runs)

    def saved_result(self, candidate_id: str) -> CaseResult:
        """The one result of a candidate, with all its runs. The report and a review both use this."""
        folder = self.results(candidate_id)
        wrong = AuditError(f"{folder}: not the one result of {candidate_id}")
        # Asked first, because a copy holds no other candidate that load() could join it with.
        if any(finding.candidate_id != candidate_id for finding in read(folder, Finding)):
            raise wrong
        found = load(folder, self.folder / "candidates", self.rules_folder)
        if [case.candidate.id for case in found] != [candidate_id]:
            raise wrong
        return found[0]

    def still_holds(self, case: CaseResult) -> bool:
        """Whether a result that was read before is still the one of the approval that is valid now.
        Something unreadable counts as a change."""
        name = case.candidate.id
        try:
            return (
                self.finished(name)
                and self.candidate(name) == case.candidate
                and digest_result(self.saved_result(name)) == digest_result(case)
            )
        except (OSError, ValueError):
            return False

    @contextmanager
    def claimed(self) -> Iterator[None]:
        """Keep every other audit and review out until this one has written its report. The system
        frees the folder when this process ends, also when it is killed, so nothing is left behind
        that a person would have to remove. An approval is still possible: see frozen()."""
        busy = (
            f"{self.folder}: another audit works on it now. Nothing was changed. Run this again "
            "when that one is done"
        )
        with locked(self.folder, busy):
            # A folder that is not ours yet is only locked. start() then takes an empty one or none.
            if self.started:
                self.mend_results()
            yield

    def publishing(self) -> AbstractContextManager[None]:
        """Keep approvals out for the moment in which the results are checked for the last time and
        the report is written. While tests run, an approval is possible."""
        return locked(self.folder / "cases")

    def mend_results(self) -> None:
        """Repair what an audit left behind that was killed while it changed the results. This comes
        before anything else, because it needs nobody's approval: it only puts back what was there.

        Only an audit has such results. So audit.json must be ours, because other tools use that name
        too, and only the folders that new_results() makes for a candidate of this audit count."""
        try:
            Audit.model_validate_json((self.folder / "audit.json").read_bytes())
        except ValueError as error:
            raise AuditError(f"{self.folder}: its audit.json is not the one of an audit") from error
        for name in [file.stem for file in (self.folder / "candidates").glob("*.json")]:
            out, old = self.results(name), self.results_folder / f".{name}.old"
            if old.exists():
                if out.exists():
                    shutil.rmtree(old)
                else:
                    old.rename(out)
            for unfinished in self.results_folder.glob(f".{name}.new-*"):
                shutil.rmtree(unfinished)

    @contextmanager
    def frozen(self, candidate_id: str) -> Iterator["Workspace"]:
        """A copy of everything that an approval covers, so that no later change can reach it. What
        is checked, what runs and what is saved as approved are then the same bytes. The results are
        not copied. Only the audit that claimed the folder changes those."""
        with tempfile.TemporaryDirectory(prefix="auditor-") as scratch:
            copy = Workspace(Path(scratch), self.rules_folder)
            copy.results_folder = self.results_folder

            def take(file: Path) -> None:
                if file.exists():
                    target = copy.folder / file.relative_to(self.folder)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, target)

            take(self.folder / "audit.json")
            take(self.archive)
            # Only its own candidate. Copying them all for each one grew with their square.
            take(self.candidate_file(candidate_id))
            take(self.draft_file(candidate_id))
            take(self.approval_file(candidate_id))
            take(self.review_file(candidate_id))
            if packages := copy.draft(candidate_id).requirements:
                take(self.folder / "cases" / packages)
            copy.audit()
            yield copy

    @contextmanager
    def new_results(self, candidate_id: str) -> Iterator[Path]:
        """A folder for new results. They replace the earlier ones only when they are complete, and
        at every moment one of the two is whole on the disk. A person may have reviewed them."""
        out = self.results(candidate_id)
        old = out.with_name(f".{candidate_id}.old")
        new = out.with_name(f".{candidate_id}.new-{secrets.token_hex(4)}")
        try:
            yield new
            if out.exists():
                out.rename(old)
            try:
                new.rename(out)
            except BaseException:
                if old.exists():
                    old.rename(out)
                raise
            shutil.rmtree(old, ignore_errors=True)
        finally:
            shutil.rmtree(new, ignore_errors=True)

    def review_for(self, case: CaseResult, review: Review) -> SavedReview:
        """A review of the result exactly as it is now."""
        return SavedReview(
            candidate_id=case.candidate.id,
            review=review,
            draft_sha256=archives.sha256(self.draft_file(case.candidate.id)),
            result_sha256=digest_result(case),
        )

    def valid_review(self, case: CaseResult) -> Review | None:
        """The saved review, or None when there is none or the result changed after it."""
        file = self.review_file(case.candidate.id)
        if not file.exists():
            return None
        saved = SavedReview.model_validate_json(file.read_bytes())
        return saved.review if saved == self.review_for(case, saved.review) else None
