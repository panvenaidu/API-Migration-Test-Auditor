"""Join saved records into cases. Refuses anything that would make the report misleading."""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from auditor.records import AnyRecord, Candidate, Finding, Rule, Run, load_record

RAN = "The test that ran: "
"""Starts the evidence that links the test the audit command ran."""


class ReportError(ValueError):
    """The saved records do not fit together."""


@dataclass(frozen=True)
class Line:
    """One sentence of an explanation, with its evidence as (text, address) pairs."""

    question: str
    text: str
    evidence: tuple[tuple[str, str | None], ...]
    model: str | None = None
    """The local AI model that wrote this sentence, or None for a fixed one."""
    notes: tuple[tuple[str, str], ...] = ()
    """What to know about a saved sentence, as (label, text), such as a correction. It is shown
    behind the sentence, which stays as it was."""


@dataclass(frozen=True)
class CaseResult:
    finding: Finding
    runs: list[Run]
    candidate: Candidate
    rule: Rule
    approval: str | None = None
    """Who allowed this test to run, when the audit command recorded it. For private reports only:
    a public page says just that it was approved."""
    warning: str | None = None
    """Something a reader must know before relying on the verdict. It never changes the verdict."""
    explanation: tuple[Line, ...] = ()
    """Text about the finding. It comes after the verdict and can never change it."""


@dataclass(frozen=True)
class Suspected:
    """A candidate with no result. It is a place to look, and nothing has been shown."""

    candidate: Candidate
    rule: Rule
    reason: str
    supported: bool = True
    """False when the tool cannot change this kind of fake answer, so no person can unblock it."""


@dataclass(frozen=True)
class ProjectSummary:
    """What was searched, so a page with no alert still says what it covers."""

    repository: str
    commit: str
    files_read: int
    files_skipped: int
    rules: list[Rule]
    skipped: list[str] = field(default_factory=list)
    """One sentence for each skipped file, when the audit recorded them."""


def read(folder: Path, kinds: type | tuple[type, ...]) -> list[AnyRecord]:
    """Read every .json record below a folder and keep the wanted kinds."""
    if not folder.is_dir():
        raise ReportError(f"{folder}: not a folder")
    found = []
    for file in sorted(folder.rglob("*.json")):
        try:
            record = load_record(file.read_bytes())
        except ValueError as error:
            raise ReportError(f"{file}: {error}") from error
        if isinstance(record, kinds):
            found.append(record)
    return found


def by_id[T: AnyRecord](records: Iterable[T]) -> dict[str, T]:
    index: dict[str, T] = {}
    for record in records:
        if record.id in index:
            raise ReportError(f"two {record.kind} records have the id {record.id}")
        index[record.id] = record
    return index


def pick[T: AnyRecord](index: dict[str, T], key: str, wanted_by: str) -> T:
    if key not in index:
        raise ReportError(f"{wanted_by} needs {key}, which was not found")
    return index[key]


def load(results: Path, candidates: Path, rules: Path) -> list[CaseResult]:
    """Runs and findings come only from results, so an older replay elsewhere cannot mix in."""
    saved = read(results, (Run, Finding))
    runs = by_id(record for record in saved if isinstance(record, Run))
    findings = by_id(record for record in saved if isinstance(record, Finding))
    if not findings:
        raise ReportError(f"{results}: no findings")
    known = by_id(read(candidates, Candidate))
    documented = by_id(read(rules, Rule))

    # A run counted twice would make the evidence look stronger than it is.
    listed = Counter(run_id for finding in findings.values() for run_id in finding.run_ids)
    if repeated := sorted(run_id for run_id, times in listed.items() if times > 1):
        raise ReportError(f"runs listed more than once: {', '.join(repeated)}")

    cases = []
    for finding in sorted(findings.values(), key=lambda item: item.id):
        own = [pick(runs, run_id, finding.id) for run_id in finding.run_ids]
        if strangers := [run.id for run in own if run.candidate_id != finding.candidate_id]:
            raise ReportError(f"{finding.id} uses runs of another case: {', '.join(strangers)}")
        candidate = pick(known, finding.candidate_id, finding.id)
        rule = pick(documented, candidate.rule_id, candidate.id)
        cases.append(CaseResult(finding, own, candidate, rule))
    # A run that no finding uses would otherwise disappear without a word.
    if hidden := sorted(runs.keys() - listed.keys()):
        raise ReportError(f"no finding uses these runs: {', '.join(hidden)}")
    return cases
