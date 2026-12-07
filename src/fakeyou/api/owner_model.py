from datetime import datetime
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from fakeyou.api.auth import OwnerContext, owner_context
from fakeyou.api.status import status_now
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY
from fakeyou.config.settings import Settings
from fakeyou.db.owner_model import (
    ItemDisclosure,
    OwnerModelEntry,
    OwnerModelImport,
    OwnerModelRepository,
    OwnerModelRevision,
    OwnerModelStore,
    RevisionEvidence,
    RevisionSource,
    RevisionStatus,
    TwinScope,
)
from fakeyou.memory.ontology import AssertionKind
from fakeyou.memory.persona import memory_group_for
from fakeyou.memory.typed_lane import (
    TypedAssertion,
    assertions_from_edges,
    typed_episode_uuid,
)
from fakeyou.orchestration.providers import open_persona_memory
from fakeyou.session.facts import Confidence, OwnerModelKind

_IDENTIFIER = rf"^{IDENTIFIER_BODY}$"
_PLAIN_TEXT = r"^[^\x00]*$"
_Topic = Annotated[str, Field(min_length=1, max_length=120, pattern=_PLAIN_TEXT)]
_Statement = Annotated[str, Field(min_length=1, max_length=2000, pattern=_PLAIN_TEXT)]
_ImportedStatements = Annotated[tuple[_Statement, ...], Field(max_length=200)]


class OwnerModelItemBody(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, str_strip_whitespace=True
    )

    kind: OwnerModelKind
    topic: _Topic
    statement: _Statement
    reason: _Statement | None = None
    confidence: Confidence = "firm"
    disclosure: ItemDisclosure = "room_speakable"
    valid_at: AwareDatetime | None = None

    def entry(self) -> OwnerModelEntry:
        return OwnerModelEntry(
            kind=self.kind,
            topic=self.topic,
            statement=self.statement,
            confidence=self.confidence,
            disclosure=self.disclosure,
            reason=self.reason,
            valid_at=self.valid_at,
        )


class RevisionEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    entry_id: str
    quote: str

    @classmethod
    def of(cls, evidence: RevisionEvidence) -> "RevisionEvidenceView":
        return cls(entry_id=evidence.entry_id, quote=evidence.quote)


class OwnerModelRevisionView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision_id: str
    item_id: str
    revision: int
    kind: OwnerModelKind
    topic: str
    statement: str
    reason: str | None
    confidence: Confidence
    disclosure: ItemDisclosure
    valid_at: datetime | None
    meeting_id: str | None
    evidence: list[RevisionEvidenceView]
    source: RevisionSource
    status: RevisionStatus
    model_version: int | None
    created_at: datetime
    decided_at: datetime | None

    @classmethod
    def of(cls, revision: OwnerModelRevision) -> "OwnerModelRevisionView":
        entry = revision.entry
        return cls(
            revision_id=revision.revision_id,
            item_id=revision.item_id,
            revision=revision.revision,
            kind=entry.kind,
            topic=entry.topic,
            statement=entry.statement,
            reason=entry.reason,
            confidence=entry.confidence,
            disclosure=entry.disclosure,
            valid_at=entry.valid_at,
            meeting_id=entry.meeting_id,
            evidence=[RevisionEvidenceView.of(item) for item in entry.evidence],
            source=revision.source,
            status=revision.status,
            model_version=revision.model_version,
            created_at=revision.created_at,
            decided_at=revision.decided_at,
        )


class TypedAssertionView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AssertionKind
    text: str
    status: str
    evidence: list[RevisionEvidenceView]
    assignee: str | None
    due_text: str | None

    @classmethod
    def of(cls, assertion: TypedAssertion) -> "TypedAssertionView":
        return cls(
            kind=assertion.kind,
            text=assertion.text,
            status=assertion.status,
            evidence=[
                RevisionEvidenceView(entry_id=item.entry_id, quote=item.quote)
                for item in assertion.evidence
            ],
            assignee=assertion.assignee,
            due_text=assertion.due_text,
        )


class ProposalEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    revision_id: str
    meeting_id: str | None
    quotes: list[RevisionEvidenceView]
    assertions: list[TypedAssertionView]


class OwnerModelImportBody(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, hide_input_in_errors=True, str_strip_whitespace=True
    )

    facts: _ImportedStatements = ()
    preferences: _ImportedStatements = ()

    def entries(self) -> list[OwnerModelEntry]:
        imported: tuple[tuple[OwnerModelKind, tuple[str, ...]], ...] = (
            ("fact", self.facts),
            ("preference", self.preferences),
        )
        return [
            OwnerModelEntry(kind=kind, topic=f"imported {kind}", statement=statement)
            for kind, statements in imported
            for statement in statements
        ]


class SkippedImportView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: OwnerModelKind
    statement: str


class OwnerModelImportView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    added: list[OwnerModelRevisionView]
    skipped: list[SkippedImportView]

    @classmethod
    def of(cls, imported: OwnerModelImport) -> "OwnerModelImportView":
        return cls(
            added=[OwnerModelRevisionView.of(revision) for revision in imported.added],
            skipped=[
                SkippedImportView(kind=entry.kind, statement=entry.statement)
                for entry in imported.skipped
            ],
        )


class OwnerModelView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    twin_id: str
    version: int
    items: list[OwnerModelRevisionView]


async def owner_model(request: Request) -> OwnerModelRepository:
    store = cast("OwnerModelStore | None", request.app.state.owner_model)
    if store is None:
        raise FakeYouError(ErrorCode.DATABASE_URL_MISSING)
    await store.require_current()
    return store


_TwinId = Annotated[str, Path(pattern=_IDENTIFIER)]


async def active_twin(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> TwinScope:
    await owner.require_twin(twin_id)
    return TwinScope(owner.principal.owner_id, twin_id)


async def owned_twin(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> TwinScope:
    await owner.require_twin(twin_id, allow_retired=True)
    return TwinScope(owner.principal.owner_id, twin_id)


router = APIRouter(prefix="/v1/twins/{twin_id}/owner-model", tags=["owner-model"])

_Scope = Annotated[TwinScope, Depends(active_twin)]
_Owned = Annotated[TwinScope, Depends(owned_twin)]
_Repository = Annotated[OwnerModelRepository, Depends(owner_model)]
_ItemId = Annotated[str, Path(pattern=_IDENTIFIER)]
_RevisionId = Annotated[str, Path(pattern=_IDENTIFIER)]


@router.get("", response_model=OwnerModelView)
async def read_owner_model(
    scope: _Owned,
    repository: _Repository,
    version: Annotated[int | None, Query(ge=0)] = None,
) -> OwnerModelView:
    snapshot = await repository.snapshot(scope, version)
    return OwnerModelView(
        twin_id=scope.twin_id,
        version=snapshot.version,
        items=[OwnerModelRevisionView.of(item) for item in snapshot.items],
    )


@router.post("", status_code=201, response_model=OwnerModelRevisionView)
async def add_owner_model_item(
    scope: _Scope, body: OwnerModelItemBody, repository: _Repository
) -> OwnerModelRevisionView:
    return OwnerModelRevisionView.of(
        await repository.add(scope, body.entry(), "owner", status_now())
    )


@router.post("/imports", response_model=OwnerModelImportView)
async def import_owner_model(
    scope: _Scope, body: OwnerModelImportBody, repository: _Repository
) -> OwnerModelImportView:
    imported = await repository.import_entries(scope, body.entries(), status_now())
    return OwnerModelImportView.of(imported)


@router.get("/proposals", response_model=list[OwnerModelRevisionView])
async def list_owner_model_proposals(
    scope: _Owned, repository: _Repository
) -> list[OwnerModelRevisionView]:
    proposals = await repository.proposals(scope)
    return [OwnerModelRevisionView.of(revision) for revision in proposals]


@router.get("/proposals/{revision_id}/evidence", response_model=ProposalEvidenceView)
async def read_proposal_evidence(
    scope: _Owned,
    revision_id: _RevisionId,
    repository: _Repository,
    request: Request,
) -> ProposalEvidenceView:
    revision = await repository.get_revision(scope, revision_id)
    if revision is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    entry = revision.entry
    assertions: list[TypedAssertionView] = []
    if entry.meeting_id is not None:
        settings = cast(Settings, request.app.state.settings)
        episode_uuid = typed_episode_uuid(
            memory_group_for(scope.owner_id, scope.twin_id), entry.meeting_id
        )
        async with open_persona_memory(settings) as memory:
            found = await memory.get_nodes_and_edges_by_episode([episode_uuid])
        assertions = [
            TypedAssertionView.of(assertion)
            for assertion in assertions_from_edges(found.edges, episode_uuid)
        ]
    return ProposalEvidenceView(
        revision_id=revision.revision_id,
        meeting_id=entry.meeting_id,
        quotes=[RevisionEvidenceView.of(item) for item in entry.evidence],
        assertions=assertions,
    )


@router.post("/proposals/{revision_id}/approve", response_model=OwnerModelRevisionView)
async def approve_owner_model_proposal(
    scope: _Scope, revision_id: _RevisionId, repository: _Repository
) -> OwnerModelRevisionView:
    decided = await repository.decide(scope, revision_id, approve=True, at=status_now())
    return OwnerModelRevisionView.of(decided)


@router.post("/proposals/{revision_id}/reject", response_model=OwnerModelRevisionView)
async def reject_owner_model_proposal(
    scope: _Scope, revision_id: _RevisionId, repository: _Repository
) -> OwnerModelRevisionView:
    decided = await repository.decide(scope, revision_id, approve=False, at=status_now())
    return OwnerModelRevisionView.of(decided)


@router.get("/items/{item_id}", response_model=list[OwnerModelRevisionView])
async def owner_model_item_history(
    scope: _Owned, item_id: _ItemId, repository: _Repository
) -> list[OwnerModelRevisionView]:
    history = await repository.history(scope, item_id)
    return [OwnerModelRevisionView.of(revision) for revision in history]


@router.post("/items/{item_id}/revisions", status_code=201, response_model=OwnerModelRevisionView)
async def revise_owner_model_item(
    scope: _Scope,
    item_id: _ItemId,
    body: OwnerModelItemBody,
    repository: _Repository,
) -> OwnerModelRevisionView:
    revised = await repository.revise(scope, item_id, body.entry(), "owner", status_now())
    return OwnerModelRevisionView.of(revised)


@router.post("/items/{item_id}/retire", response_model=OwnerModelRevisionView)
async def retire_owner_model_item(
    scope: _Scope, item_id: _ItemId, repository: _Repository
) -> OwnerModelRevisionView:
    retired = await repository.retire(scope, item_id, status_now())
    return OwnerModelRevisionView.of(retired)


@router.delete("/items/{item_id}", status_code=204)
async def forget_owner_model_item(
    scope: _Owned, item_id: _ItemId, repository: _Repository
) -> Response:
    await repository.forget(scope, item_id, status_now())
    return Response(status_code=204)
