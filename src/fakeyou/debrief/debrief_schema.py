from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from fakeyou.catalog.errors import FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY, SessionIdField

ABSENT_CLAIMS = frozenset({"", "null", "none", "unknown", "n/a"})


def _absent_as_none(value: object) -> object:
    if isinstance(value, str) and value.strip().casefold() in ABSENT_CLAIMS:
        return None
    return value


ClaimText = Annotated[str | None, BeforeValidator(_absent_as_none)]
ItemKind = Literal["decision_claim", "proposal", "action_item", "open_question", "owner_decision"]
ItemStatus = Literal["stated", "proposed", "needs_owner", "uncertain"]
SourceKind = Literal["participant", "twin", "screen", "chat"]


class EvidenceRef(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    entry_id: Annotated[str, StringConstraints(min_length=1)]
    quote: Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class DebriefItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    kind: ItemKind
    text: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    status: ItemStatus
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=10)]
    assignee_claim: ClaimText = None
    due_text: ClaimText = None
    approval_claim: bool | None = None

    @model_validator(mode="after")
    def kind_matches_status(self) -> Self:
        allowed = {
            "decision_claim": {"stated", "needs_owner", "uncertain"},
            "proposal": {"proposed", "needs_owner", "uncertain"},
            "action_item": {"stated", "proposed", "needs_owner", "uncertain"},
            "open_question": {"stated", "needs_owner", "uncertain"},
            "owner_decision": {"needs_owner", "uncertain"},
        }
        if self.status not in allowed[self.kind]:
            raise ValueError("item status is incompatible with kind")
        return self


class ObjectiveFinding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    objective_id: Annotated[
        str,
        StringConstraints(pattern=rf"^(objective|question):{IDENTIFIER_BODY}$"),
    ]
    status: Literal["addressed", "open", "uncertain"]
    evidence: Annotated[tuple[EvidenceRef, ...], Field(max_length=10)]

    @model_validator(mode="after")
    def addressed_has_evidence(self) -> Self:
        if self.status == "addressed" and not self.evidence:
            raise ValueError("addressed finding requires evidence")
        return self


class OwnerModelProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    kind: Literal["position", "preference", "decision_rule", "style_example", "fact"]
    topic: Annotated[str, StringConstraints(min_length=1, max_length=200)]
    statement: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    evidence: Annotated[tuple[EvidenceRef, ...], Field(min_length=1, max_length=10)]


class DebriefDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    items: Annotated[tuple[DebriefItem, ...], Field(max_length=100)]
    findings: Annotated[tuple[ObjectiveFinding, ...], Field(max_length=40)]
    owner_model_proposals: Annotated[tuple[OwnerModelProposal, ...], Field(max_length=20)] = ()


class EvidenceSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: Annotated[str, StringConstraints(min_length=1)]
    text: str
    kind: SourceKind
    participant_id: str
    at: AwareDatetime


class DebriefReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Literal["meeting_debrief/v1"]
    owner_id: SessionIdField
    twin_id: SessionIdField
    meeting_id: SessionIdField
    record_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    context_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None
    correction_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    generated_at: AwareDatetime
    provider: Annotated[str, StringConstraints(min_length=1)]
    model: Annotated[str, StringConstraints(min_length=1)]
    source_count: Annotated[int, Field(ge=0)]
    chunk_count: Annotated[int, Field(ge=1, le=20)]
    status: Literal["completed"]
    review_status: Literal["unreviewed"]
    items: Annotated[tuple[DebriefItem, ...], Field(max_length=100)]
    findings: Annotated[tuple[ObjectiveFinding, ...], Field(max_length=40)]
    owner_model_proposals: Annotated[tuple[OwnerModelProposal, ...], Field(max_length=20)] = ()
    evidence_sources: tuple[EvidenceSource, ...]
    source_limitations: tuple[str, ...]


class DebriefValidationError(FakeYouError, ValueError):
    pass
