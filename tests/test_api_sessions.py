import json
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from procrastinate.testing import InMemoryConnector

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.auth import account_store
from fakeyou.api.owner_model import owner_model
from fakeyou.api.schemas import SessionCreate, build_snapshot
from fakeyou.api.sessions import SessionStore
from fakeyou.api.status import queued_jobs, session_status
from fakeyou.config.identifiers import is_identifier
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import NewAccount
from fakeyou.db.jobs import build_job_queue
from fakeyou.db.owner_model import (
    OwnerModelEntry,
    OwnerModelRevision,
    OwnerModelSnapshot,
    TwinScope,
)
from fakeyou.db.session_status import PhaseUpdate
from fakeyou.foundation.taxonomy import PublicPhase, TerminalReason
from fakeyou.persistence.owner_model import FrozenOwnerModel
from tests._account_fakes import MemoryAccounts
from tests._session_status_fakes import MemoryOwnerModel, MemorySessionStatus

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"
BASE_URL = "http://testserver"
AT = "2026-10-03T12:00:00+00:00"
OWNER_TOKEN = "owner-secret"
ADMIN_TOKEN = "admin-secret"


def _example_documents() -> tuple[dict[str, Any], dict[str, Any]]:
    persona = json.loads((EXAMPLES / "persona.example.json").read_text(encoding="utf-8"))
    brief = json.loads((EXAMPLES / "meeting-brief.example.json").read_text(encoding="utf-8"))
    brief.pop("meeting_id", None)
    return persona, brief


def _session_payload() -> dict[str, Any]:
    persona, brief = _example_documents()
    return {
        "link": "https://meet.google.com/abc-defg-hij",
        "meeting_id": "brief-demo-1003",
        "owner_id": "demo_owner",
        "twin_id": "demo_twin",
        "audio": True,
        "conversation": True,
        "persona": persona,
        "brief": brief,
    }


SESSION_PAYLOAD: dict[str, Any] = _session_payload()
STATUS_AT = datetime(2026, 10, 28, 10, 0, tzinfo=UTC)


class RecordingTransport:
    pass


ACCOUNTS_AT = datetime(2026, 10, 1, tzinfo=UTC)
TWINS = {"demo_owner": ("demo_twin", "other_twin"), "rival_owner": ("rival_twin",)}


def seeded_accounts() -> MemoryAccounts:
    accounts = MemoryAccounts()
    for account_id, twin_ids in TWINS.items():
        accounts.seed(NewAccount(account_id, f"{account_id}@example.com", account_id), ACCOUNTS_AT)
        for twin_id in twin_ids:
            accounts.seed_twin(account_id, twin_id, ACCOUNTS_AT)
    accounts.seed(
        NewAccount("demo_admin", "admin@example.com", "Admin", is_admin=True), ACCOUNTS_AT
    )
    accounts.install_token("demo_owner", "tests", OWNER_TOKEN, ACCOUNTS_AT)
    accounts.install_token("demo_admin", "tests", ADMIN_TOKEN, ACCOUNTS_AT)
    return accounts


class ApiHarness:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.accounts = seeded_accounts()
        self.transport = RecordingTransport()
        self.status = MemorySessionStatus()
        self.accounts.sessions = self.status
        self.store = SessionStore(self.status)
        self.app = create_app(
            settings,
            ApiDeps(
                transport=lambda: self.transport,
                snapshot_store=lambda: self.store,
                now_iso=lambda: AT,
            ),
        )
        self.app.dependency_overrides[session_status] = lambda: self.status
        self.jobs = build_job_queue(InMemoryConnector())
        self.app.dependency_overrides[queued_jobs] = lambda: self.jobs
        self.owner_model = MemoryOwnerModel()
        self.app.dependency_overrides[owner_model] = lambda: self.owner_model
        self.app.dependency_overrides[account_store] = lambda: self.accounts
        self.client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self.app), base_url=BASE_URL
        )

    @property
    def base_url(self) -> str:
        return BASE_URL

    def _headers(self, principal: str | None, headers: Mapping[str, str] | None) -> dict[str, str]:
        resolved = dict(headers or {})
        if any(name.lower() == "authorization" for name in resolved):
            return resolved
        token = {"owner": OWNER_TOKEN, "admin": ADMIN_TOKEN}.get(principal or "")
        if token is not None:
            resolved["Authorization"] = f"Bearer {token}"
        return resolved

    async def get(
        self,
        path: str,
        *,
        principal: str | None = "owner",
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        return await self.client.get(path, headers=self._headers(principal, headers))

    async def post(
        self,
        path: str,
        *,
        principal: str | None = "owner",
        json: object = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx2.Response:
        return await self.client.post(path, json=json, headers=self._headers(principal, headers))

    async def put(
        self,
        path: str,
        *,
        principal: str | None = "owner",
        json: object = None,
    ) -> httpx2.Response:
        return await self.client.put(path, json=json, headers=self._headers(principal, None))

    async def delete(self, path: str, *, principal: str | None = "owner") -> httpx2.Response:
        return await self.client.delete(path, headers=self._headers(principal, None))

    async def create_terminal_session(
        self,
        *,
        phase: PublicPhase = "ended",
        terminal_reason: TerminalReason = "stopped_by_owner",
        meeting_id: str | None = None,
    ) -> str:
        session_id = meeting_id if meeting_id is not None else uuid4().hex
        payload = {**SESSION_PAYLOAD, "meeting_id": session_id}
        create = SessionCreate.model_validate(payload)
        snapshot = build_snapshot(create, meeting_id=session_id, at=AT)
        await self.status.create(
            session_id, create.owner_id, STATUS_AT, payload=snapshot.model_dump(mode="json")
        )
        await self.status.record_phase(
            session_id, PhaseUpdate(phase, STATUS_AT, terminal_reason=terminal_reason)
        )
        return session_id

    async def aclose(self) -> None:
        await self.client.aclose()


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
    harness = ApiHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def _seed_foreign_session(api: ApiHarness, meeting_id: str) -> None:
    create = SessionCreate.model_validate(
        {
            "link": "https://meet.google.com/abc-defg-hij",
            "meeting_id": meeting_id,
            "owner_id": "other_owner",
            "twin_id": "other_twin",
        }
    )
    snapshot = build_snapshot(create, meeting_id=meeting_id, at=AT)
    await api.status.create(
        meeting_id, "other_owner", STATUS_AT, payload=snapshot.model_dump(mode="json")
    )


def _property_names(node: object) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        properties = node.get("properties")
        if isinstance(properties, dict):
            names.update(properties)
        for value in node.values():
            names |= _property_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= _property_names(value)
    return names


async def test_create_carries_the_inbound_trace_and_mints_one_when_absent(
    api: ApiHarness,
) -> None:
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    carried = await api.post(
        "/v1/sessions",
        json=SESSION_PAYLOAD,
        headers={"traceparent": f"00-{trace_id}-00f067aa0ba902b7-01"},
    )
    minted = await api.post(
        "/v1/sessions", json={**SESSION_PAYLOAD, "meeting_id": "brief-demo-1004"}
    )

    assert carried.json()["trace_id"] == trace_id
    stored = await api.store.load(carried.json()["meeting_id"])
    assert stored is not None
    assert stored.trace_id == trace_id
    minted_id = minted.json()["trace_id"]
    assert isinstance(minted_id, str)
    assert len(minted_id) == 32
    assert minted_id != trace_id


async def test_create_freezes_snapshot_and_join_records_the_wish(api: ApiHarness) -> None:
    created = await api.post("/v1/sessions", json=SESSION_PAYLOAD)
    assert created.status_code == 201
    body = created.json()
    assert body["phase"] == "created"
    assert len(body["snapshot_sha256"]) == 64
    assert "persona" not in body
    assert "path" not in created.text
    stored = await api.store.load(body["meeting_id"])
    assert stored is not None
    assert stored.snapshot_sha256 == body["snapshot_sha256"]
    assert (await api.post(f"/v1/sessions/{body['meeting_id']}/join")).status_code == 202
    joined = await api.status.get(body["meeting_id"])
    assert joined is not None
    assert joined.desired_state == "joined"


async def test_create_freezes_the_twin_owner_model_into_the_snapshot(api: ApiHarness) -> None:
    approved = OwnerModelRevision(
        revision_id="r1",
        item_id="ship",
        revision=1,
        scope=TwinScope("demo_owner", "demo_twin"),
        entry=OwnerModelEntry("position", "release", "Ship after the load test passes."),
        source="owner",
        status="approved",
        model_version=4,
        created_at=STATUS_AT,
        decided_at=STATUS_AT,
    )
    api.owner_model.current = OwnerModelSnapshot(version=4, items=(approved,))

    created = await api.post("/v1/sessions", json=SESSION_PAYLOAD)

    stored = await api.store.load(created.json()["meeting_id"])
    assert stored is not None
    assert api.owner_model.scopes == [TwinScope("demo_owner", "demo_twin")]
    assert stored.owner_model == FrozenOwnerModel.model_validate(
        {
            "version": 4,
            "items": [
                {
                    "item_id": "ship",
                    "kind": "position",
                    "topic": "release",
                    "statement": "Ship after the load test passes.",
                    "confidence": "firm",
                    "disclosure": "room_speakable",
                }
            ],
        }
    )
    unfrozen = build_snapshot(
        SessionCreate.model_validate(SESSION_PAYLOAD), meeting_id=stored.meeting_id, at=AT
    )
    assert unfrozen.snapshot_sha256 != stored.snapshot_sha256


async def test_create_rejects_principal_and_document_mismatch(api: ApiHarness) -> None:
    wrong_owner = {**SESSION_PAYLOAD, "owner_id": "other_owner"}
    response = await api.post("/v1/sessions", json=wrong_owner)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "persona.identity_mismatch"


async def test_stop_is_idempotent_after_terminal_and_hidden_cross_owner(api: ApiHarness) -> None:
    meeting_id = await api.create_terminal_session()
    stopped = await api.post(f"/v1/sessions/{meeting_id}/stop")
    assert stopped.status_code == 200
    assert stopped.json()["terminal_reason"] == "stopped_by_owner"
    assert (
        await api.get(f"/v1/sessions/{meeting_id}", headers={"Authorization": "Bearer [REDACTED]"})
    ).status_code == 401


async def test_document_identity_mismatches_are_named_catalog_errors(api: ApiHarness) -> None:
    persona, brief = _example_documents()
    broken_persona = {**SESSION_PAYLOAD, "persona": {**persona, "twin_id": "other_twin"}}
    response = await api.post("/v1/sessions", json=broken_persona)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "persona.identity_mismatch"
    broken_brief = {**SESSION_PAYLOAD, "brief": {**brief, "owner_id": "other_owner"}}
    response = await api.post("/v1/sessions", json=broken_brief)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "meeting.brief_scope_mismatch"


async def test_a_persona_with_owner_knowledge_points_to_the_owner_model_import(
    api: ApiHarness,
) -> None:
    persona, _brief = _example_documents()
    old_persona = {**persona, "verified_facts": ["The Orchid beta launch is planned."]}

    response = await api.post("/v1/sessions", json={**SESSION_PAYLOAD, "persona": old_persona})

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "persona.knowledge_moved"
    assert "fakeyou owner-model import --persona PATH" in response.json()["error"]["message"]


async def test_resume_on_created_session_is_a_conflict(api: ApiHarness) -> None:
    body = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()
    response = await api.post(f"/v1/sessions/{body['meeting_id']}/resume")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "meeting.unfinished_session"


async def test_join_twice_and_join_after_terminal_are_named_conflicts(api: ApiHarness) -> None:
    body = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()
    meeting_id = body["meeting_id"]
    assert (await api.post(f"/v1/sessions/{meeting_id}/join")).status_code == 202
    again = await api.post(f"/v1/sessions/{meeting_id}/join")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "meeting.unfinished_session"
    terminal_id = await api.create_terminal_session()
    ended = await api.post(f"/v1/sessions/{terminal_id}/join")
    assert ended.status_code == 409
    assert ended.json()["error"]["code"] == "meeting.already_ended"


@pytest.mark.parametrize(
    "twin_id", ["rival_twin", "retired_twin", "missing_twin"], ids=["foreign", "retired", "missing"]
)
async def test_a_session_starts_only_on_an_owned_active_twin(api: ApiHarness, twin_id: str) -> None:
    api.accounts.seed_twin("demo_owner", "retired_twin", ACCOUNTS_AT)
    await api.accounts.retire_twin("demo_owner", "retired_twin", ACCOUNTS_AT)
    persona, _brief = _example_documents()
    payload = {
        **SESSION_PAYLOAD,
        "twin_id": twin_id,
        "persona": {**persona, "twin_id": twin_id},
        "brief": None,
    }

    response = await api.post("/v1/sessions", json=payload)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "twin.unknown"
    assert await api.status.get(SESSION_PAYLOAD["meeting_id"]) is None


async def test_a_meeting_id_taken_by_another_account_does_not_reveal_its_state(
    api: ApiHarness,
) -> None:
    await _seed_foreign_session(api, "taken-1")
    await api.status.record_phase(
        "taken-1", PhaseUpdate("ended", STATUS_AT, terminal_reason="stopped_by_owner")
    )
    own_ended = await api.create_terminal_session(meeting_id="mine-1")

    foreign = await api.post("/v1/sessions", json={**SESSION_PAYLOAD, "meeting_id": "taken-1"})
    own = await api.post("/v1/sessions", json={**SESSION_PAYLOAD, "meeting_id": own_ended})

    assert foreign.status_code == 409
    assert foreign.json()["error"]["code"] == "meeting.unfinished_session"
    assert own.json()["error"]["code"] == "meeting.already_ended"


async def test_cross_owner_snapshot_is_a_404(api: ApiHarness) -> None:
    await _seed_foreign_session(api, "other-owner-1")
    response = await api.get("/v1/sessions/other-owner-1")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "api.not_found"


async def test_list_returns_only_the_principal_sessions(api: ApiHarness) -> None:
    mine = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()
    await _seed_foreign_session(api, "other-owner-1")
    listed = (await api.get("/v1/sessions")).json()
    assert [item["meeting_id"] for item in listed] == [mine["meeting_id"]]


async def test_session_responses_carry_no_paths_or_settings(api: ApiHarness) -> None:
    created = await api.post("/v1/sessions", json=SESSION_PAYLOAD)
    body = created.json()
    assert set(body) == {
        "meeting_id",
        "title",
        "phase",
        "desired_state",
        "snapshot_sha256",
        "owner_id",
        "twin_id",
        "created_at",
        "trace_id",
        "terminal_reason",
        "detail",
    }
    assert "path" not in created.text
    assert "container" not in created.text
    assert str(api.settings.paths.record_dir) not in created.text
    status = await api.get(f"/v1/sessions/{body['meeting_id']}")
    assert status.status_code == 200
    assert status.json() == body


async def test_server_issues_uuid4_hex_meeting_ids(api: ApiHarness) -> None:
    payload = {
        "link": "https://meet.google.com/abc-defg-hij",
        "owner_id": "demo_owner",
        "twin_id": "demo_twin",
    }
    body = (await api.post("/v1/sessions", json=payload)).json()
    meeting_id = body["meeting_id"]
    assert len(meeting_id) == 32
    assert is_identifier(meeting_id)
    assert all(character in "0123456789abcdef" for character in meeting_id)


async def test_openapi_covers_the_six_session_operations_without_path_fields(
    api: ApiHarness,
) -> None:
    document = (await api.get("/openapi.json")).json()
    operations = {
        (method, path)
        for path, methods in document["paths"].items()
        for method in methods
        if method in {"get", "post", "put", "delete", "patch"}
    }
    expected = {
        ("post", "/v1/sessions"),
        ("get", "/v1/sessions"),
        ("get", "/v1/sessions/{meeting_id}"),
        ("post", "/v1/sessions/{meeting_id}/join"),
        ("post", "/v1/sessions/{meeting_id}/stop"),
        ("post", "/v1/sessions/{meeting_id}/resume"),
    }
    assert expected <= operations
    fields = _property_names(document)
    assert not [name for name in fields if name.endswith("_path") or name.startswith("container_")]


async def test_the_api_records_what_the_owner_wants_and_never_the_phase(api: ApiHarness) -> None:
    meeting_id = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()["meeting_id"]

    joined = (await api.post(f"/v1/sessions/{meeting_id}/join")).json()
    stopped = (await api.post(f"/v1/sessions/{meeting_id}/stop")).json()

    assert (joined["desired_state"], joined["phase"]) == ("joined", "created")
    assert (stopped["desired_state"], stopped["phase"]) == ("stopped", "created")


async def test_a_finished_session_shows_why_it_ended(api: ApiHarness) -> None:
    meeting_id = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()["meeting_id"]
    await api.status.record_phase(
        meeting_id,
        PhaseUpdate(
            "ended",
            STATUS_AT,
            terminal_reason="left_by_participant",
            detail="twin left the call on request",
        ),
    )

    body = (await api.get(f"/v1/sessions/{meeting_id}")).json()

    assert (body["phase"], body["terminal_reason"], body["detail"]) == (
        "ended",
        "left_by_participant",
        "twin left the call on request",
    )


async def test_an_owner_can_join_again_after_stopping_before_the_twin_joined(
    api: ApiHarness,
) -> None:
    meeting_id = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()["meeting_id"]

    await api.post(f"/v1/sessions/{meeting_id}/stop")
    joined = await api.post(f"/v1/sessions/{meeting_id}/join")
    again = await api.post(f"/v1/sessions/{meeting_id}/join")

    assert joined.status_code == 202
    assert joined.json()["desired_state"] == "joined"
    assert again.status_code == 409


async def test_a_stopped_session_can_still_be_resumed_to_finish(api: ApiHarness) -> None:
    meeting_id = (await api.post("/v1/sessions", json=SESSION_PAYLOAD)).json()["meeting_id"]
    await api.post(f"/v1/sessions/{meeting_id}/join")
    await api.post(f"/v1/sessions/{meeting_id}/stop")

    resumed = await api.post(f"/v1/sessions/{meeting_id}/resume")

    assert resumed.status_code == 202


async def test_a_session_whose_create_fails_leaves_no_status(
    api: ApiHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_store(*_args: object, **_kwargs: object) -> None:
        raise OSError("database gone")

    monkeypatch.setattr(api.status, "create", broken_store)

    with pytest.raises(OSError, match="database gone"):
        await api.post("/v1/sessions", json={**SESSION_PAYLOAD, "meeting_id": "m-disk"})

    assert await api.status.get("m-disk") is None
