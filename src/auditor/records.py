"""The four records passed between modules: rule, candidate, run and finding.

This is the shared interface. Change it in its own pull request, and raise
SCHEMA_VERSION when an existing record would no longer load or would mean something else.
"""

from datetime import date
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, model_validator

SCHEMA_VERSION = 1

Id = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.-]*$")]
Text = Annotated[str, Field(min_length=1)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Commit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Url = Annotated[str, Field(pattern=r"^https://")]
Method = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
Status = Annotated[int, Field(ge=100, le=599)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Record(Model):
    schema_version: Literal[1]
    id: Id


# Rule: one documented API change.


class ResponseMatch(Model):
    method: Method
    route: Annotated[str, Field(pattern=r"^/")]
    """Path template as GitHub documents it, such as /repos/{owner}/{repo}/pulls."""
    status: Status
    field_path: Text
    """Dotted path from the JSON root. [] means every item of a list: [].merge_commit_sha."""


class Citation(Model):
    url: Url
    """Page for a person to read."""
    source_url: Url
    """The same text at a fixed revision."""
    source_sha256: Sha256
    retrieved: date


class RuleExample(Model):
    description: Text
    method: Method
    path: Annotated[str, Field(pattern=r"^/")]
    api_version: Text
    status: Status
    body: JsonValue


class Rule(Record):
    kind: Literal["rule"]
    provider: Literal["github"]
    api_version: Text
    change: Literal["response_field_removed"]
    summary: Text
    matches: Annotated[list[ResponseMatch], Field(min_length=1)]
    citation: Citation
    positive_example: RuleExample
    near_miss: RuleExample
    limits: list[Text]


# Candidate: a test that a rule may affect.


class SourceLocation(Model):
    role: Literal["test", "mock", "version_header", "field_read"]
    path: Text
    line: Annotated[int, Field(ge=1)]


class Candidate(Record):
    kind: Literal["candidate"]
    rule_id: Id
    repository: Url
    commit: Commit
    test_id: Text
    scenario: Literal["current_version", "proposed_upgrade"]
    observed_version: Text | None
    """Version the code requests today, or null when it could not be determined."""
    target_version: Text | None
    """Version to simulate. Set only for a proposed upgrade, and only by the developer."""
    locations: Annotated[list[SourceLocation], Field(min_length=1)]
    reasons: Annotated[list[Text], Field(min_length=1)]
    coverage_gaps: list[Text]

    @model_validator(mode="after")
    def target_belongs_to_upgrades(self) -> Self:
        if (self.scenario == "proposed_upgrade") != (self.target_version is not None):
            raise ValueError("target_version is required for a proposed_upgrade and only then")
        return self


# Run: one execution of one test.


class Run(Record):
    kind: Literal["run"]
    candidate_id: Id
    arm: Literal["original", "control", "change"]
    """Untouched, JSON round trip only, or the same round trip with the rule applied."""
    attempt: Annotated[int, Field(ge=1)]
    input_digests: Annotated[dict[str, Sha256], Field(min_length=1)]
    match_count: Annotated[int, Field(ge=0)] | None
    """Fields the rule matched, or null when nothing was counting (the original arm)."""
    outcome: Literal["passed", "failed", "error", "timeout", "unsupported"]
    duration_seconds: Annotated[float, Field(ge=0)]
    detail: str | None
    """Redacted assertion or the reason there is no result. Never a raw payload or header."""

    @model_validator(mode="after")
    def replay_arms_count_matches(self) -> Self:
        finished = self.outcome in ("passed", "failed")
        if finished and (self.arm == "original") != (self.match_count is None):
            raise ValueError("match_count is required for control and change runs only")
        return self


# Finding: what a group of runs shows. Automatic and human conclusions stay separate.


class Evidence(Model):
    claim: Text
    url: Url


class Review(Model):
    reviewer: Text
    reviewed: date
    verdict: Literal[
        "confirmed_current_bug",
        "future_migration_risk",
        "test_maintenance_needed",
        "not_a_bug",
        "inconclusive",
    ]
    basis: Text
    """The independent check behind the verdict. A failed replay is not enough."""


class Finding(Record):
    kind: Literal["finding"]
    candidate_id: Id
    run_ids: list[Id]
    observation: Literal["unsupported", "inconclusive", "no_regression_observed", "replay_failed"]
    """Computed from the runs alone. It can never claim a bug."""
    evidence: list[Evidence]
    limits: Annotated[list[Text], Field(min_length=1)]
    review: Review | None

    @model_validator(mode="after")
    def conclusions_need_runs(self) -> Self:
        if self.observation in ("no_regression_observed", "replay_failed") and not self.run_ids:
            raise ValueError(f"{self.observation} needs at least one run")
        return self


AnyRecord = Annotated[Rule | Candidate | Run | Finding, Field(discriminator="kind")]
_adapter: TypeAdapter[AnyRecord] = TypeAdapter(AnyRecord)


def load_record(data: str | bytes) -> AnyRecord:
    """Parse one JSON record. Raises pydantic.ValidationError when it is invalid."""
    return _adapter.validate_json(data)
