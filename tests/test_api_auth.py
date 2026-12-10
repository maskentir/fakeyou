import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2
import pytest
from procrastinate.testing import InMemoryConnector

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.auth import Principal, account_store, require_owned, session_cookie_name
from fakeyou.api.owner_model import owner_model
from fakeyou.api.ratelimit import RateLimiter
from fakeyou.api.schemas import SessionCreate, build_snapshot
from fakeyou.api.status import queued_jobs, session_status
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import JobQueue, build_job_queue
from tests._account_fakes import MemoryAccounts
from tests._sanitize_support import SYNTHETIC_MARKERS, assert_no_synthetic_markers
from tests._session_status_fakes import MemoryOwnerModel, MemorySessionStatus
from tests.test_api_sessions import ACCOUNTS_AT, seeded_accounts

AT = "2026-10-03T12:00:00+00:00"
PERSONA_EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "persona.example.json"
SESSION_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("post", "/v1/sessions"),
    ("post", "/v1/sessions/m-1/join"),
    ("post", "/v1/sessions/m-1/stop"),
    ("post", "/v1/sessions/m-1/resume"),
    ("get", "/v1/sessions/m-1"),
    ("get", "/v1/sessions/m-1/events"),
    ("get", "/v1/sessions"),
)
SESSION_PATH_OPERATIONS: tuple[tuple[str, str], ...] = tuple(
    operation for operation in SESSION_OPERATIONS if operation[1] != "/v1/sessions"
)
MEMORY_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("post", "/v1/sessions/m-1/ingestions"),
    ("get", "/v1/sessions/m-1/ingestion"),
    ("post", "/v1/sessions/m-1/debriefs"),
    ("get", "/v1/sessions/m-1/debrief"),
    ("get", "/v1/sessions/m-1/report"),
    ("get", "/v1/jobs/1-0"),
)
MEMORY_SESSION_OPERATIONS: tuple[tuple[str, str], ...] = tuple(
    operation for operation in MEMORY_OPERATIONS if operation[1] != "/v1/jobs/1-0"
)
TWIN_OPERATIONS: tuple[tuple[str, str], ...] = (("post", "/v1/twins/demo_twin/reembeddings"),)
ALL_OPERATIONS: tuple[tuple[str, str], ...] = (
    SESSION_OPERATIONS + MEMORY_OPERATIONS + TWIN_OPERATIONS
)
SESSION_BODY_POST_OPERATIONS: tuple[tuple[str, str], ...] = (("post", "/v1/sessions"),)


@asynccontextmanager
async def _client(
    settings: Settings,
    *,
    accounts: MemoryAccounts | None = None,
    jobs: JobQueue | None = None,
    status: MemorySessionStatus | None = None,
) -> AsyncIterator[httpx2.AsyncClient]:
    seeded = seeded_accounts() if accounts is None else accounts
    if status is None:
        status = MemorySessionStatus()
    app = create_app(
        settings,
        ApiDeps(test_routes=True),
    )
    app.dependency_overrides[session_status] = lambda: status
    app.dependency_overrides[owner_model] = lambda: MemoryOwnerModel()
    app.dependency_overrides[queued_jobs] = lambda: jobs
    app.dependency_overrides[account_store] = lambda: seeded
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        yield client


async def test_missing_wrong_and_cross_principal_tokens(settings: Settings) -> None:
    async with _client(settings) as client:
        assert (await client.get("/v1/test/owner")).status_code == 401
        assert (
            await client.get("/v1/test/owner", headers={"Authorization": "Bearer wrong"})
        ).status_code == 401
        assert (
            await client.get("/v1/test/admin", headers={"Authorization": "Bearer owner-secret"})
        ).status_code == 403
        ok = await client.get("/v1/test/owner", headers={"Authorization": "Bearer owner-secret"})
        admin_ok = await client.get(
            "/v1/test/admin", headers={"Authorization": "Bearer admin-secret"}
        )
    assert ok.status_code == 200
    assert ok.json()["owner_id"] == "demo_owner"
    assert admin_ok.json() == {"owner_id": "demo_admin", "is_admin": True}


async def test_a_web_session_cookie_signs_the_owner_in(settings: Settings) -> None:
    accounts = seeded_accounts()
    secret = await accounts.open_session("demo_owner", datetime.now(UTC), timedelta(hours=1))
    async with _client(settings, accounts=accounts) as client:
        cookie = {"Cookie": f"{session_cookie_name(settings.sign_in)}={secret}"}
        signed_in = await client.get("/v1/test/owner", headers=cookie)
        await accounts.revoke_session(secret, ACCOUNTS_AT)
        revoked = await client.get("/v1/test/owner", headers=cookie)
    assert signed_in.json() == {"owner_id": "demo_owner"}
    assert revoked.status_code == 401


@pytest.mark.parametrize("header", ["Bearer", "Bearer ", "Basic secret", "secret", "bearer secret"])
async def test_malformed_authorization_headers_fail_closed(settings: Settings, header: str) -> None:
    async with _client(settings) as client:
        response = await client.get("/v1/test/owner", headers={"Authorization": header})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "api.unauthorized"


async def test_a_revoked_token_no_longer_signs_in(settings: Settings) -> None:
    accounts = seeded_accounts()
    [token] = await accounts.tokens("demo_owner")
    await accounts.revoke_token("demo_owner", token.token_id, ACCOUNTS_AT)
    async with _client(settings, accounts=accounts) as client:
        response = await client.get(
            "/v1/test/owner", headers={"Authorization": "Bearer owner-secret"}
        )
    assert response.status_code == 401


async def test_rate_limit_returns_429_with_catalog_code(settings: Settings) -> None:
    settings.api.rate_limit_per_minute = 2
    async with _client(settings) as client:
        headers = {"Authorization": "Bearer owner-secret"}
        codes = [
            (await client.get("/v1/test/owner", headers=headers)).status_code for _ in range(3)
        ]
        limited = await client.get("/v1/test/owner", headers=headers)
    assert codes == [200, 200, 429]
    assert limited.json()["error"]["code"] == "api.rate_limited"


async def test_rejected_marker_token_leaks_nowhere(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    marker = SYNTHETIC_MARKERS[0]
    with caplog.at_level(logging.DEBUG):
        async with _client(settings) as client:
            response = await client.get(
                "/v1/test/owner", headers={"Authorization": f"Bearer {marker}"}
            )
    assert response.status_code == 401
    assert_no_synthetic_markers(response.text)
    assert_no_synthetic_markers(dict(response.headers))
    assert_no_synthetic_markers(caplog.text)


async def test_test_routes_are_absent_without_the_flag(settings: Settings) -> None:
    app = create_app(settings)
    transport = httpx2.ASGITransport(app=app)
    async with httpx2.AsyncClient(transport=transport, base_url="http://testserver") as client:
        assert (await client.get("/v1/test/owner")).status_code == 404


def test_require_owned_hides_other_owners() -> None:
    owner = Principal(owner_id="owner-1", is_admin=False)
    require_owned(owner, "owner-1")
    with pytest.raises(FakeYouError, match="resource not found") as caught:
        require_owned(owner, "owner-2")
    assert caught.value.code is ErrorCode.API_NOT_FOUND


def test_rate_limiter_counts_per_identity_and_window() -> None:
    limiter = RateLimiter(1)
    owner = Principal(owner_id="owner-1", is_admin=False)
    admin = Principal(owner_id="admin-1", is_admin=True)
    limiter.check(owner, at=10.0)
    limiter.check(admin, at=10.0)
    with pytest.raises(FakeYouError, match="too many requests"):
        limiter.check(owner, at=69.999)
    limiter.check(owner, at=70.0)


@pytest.mark.parametrize(("method", "path"), ALL_OPERATIONS)
async def test_session_routes_reject_missing_credentials(
    settings: Settings, method: str, path: str
) -> None:
    async with _client(settings) as client:
        response = await client.request(method.upper(), path, json={} if method == "post" else None)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "api.unauthorized"


def _valid_body(method: str, path: str) -> object | None:
    if method != "post":
        return None
    if path.endswith("/ingestions"):
        return {"kind": "ingest"}
    if path.endswith("/debriefs"):
        return {"force": False}
    return {}


@pytest.mark.parametrize(("method", "path"), SESSION_PATH_OPERATIONS + MEMORY_SESSION_OPERATIONS)
async def test_other_owner_snapshots_are_not_found(
    settings: Settings, method: str, path: str
) -> None:
    create = SessionCreate.model_validate(
        {
            "link": "https://meet.google.com/abc-defg-hij",
            "meeting_id": "m-1",
            "owner_id": "someone_else",
            "twin_id": "someone_else_twin",
        }
    )
    status = MemorySessionStatus()
    snapshot = build_snapshot(create, meeting_id="m-1", at=AT)
    status.seed(snapshot.model_dump(mode="json"), datetime.fromisoformat(AT))
    async with _client(settings, status=status) as client:
        response = await client.request(
            method.upper(),
            path,
            headers={"Authorization": "Bearer owner-secret"},
            json=_valid_body(method, path),
        )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "api.not_found"


@pytest.mark.parametrize(("method", "path"), SESSION_BODY_POST_OPERATIONS)
async def test_broken_json_bodies_are_input_invalid(
    settings: Settings, method: str, path: str
) -> None:
    async with _client(settings) as client:
        response = await client.request(
            method.upper(),
            path,
            headers={
                "Authorization": "Bearer owner-secret",
                "Content-Type": "application/json",
            },
            content=b"{broken",
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "input.invalid"


async def test_list_sessions_rate_limit_returns_429(settings: Settings) -> None:
    settings.api.rate_limit_per_minute = 1
    async with _client(settings) as client:
        headers = {"Authorization": "Bearer owner-secret"}
        first = await client.get("/v1/sessions", headers=headers)
        second = await client.get("/v1/sessions", headers=headers)
    assert first.status_code == 200
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "api.rate_limited"


async def test_job_of_another_owner_is_not_found_through_the_auth_matrix(
    settings: Settings,
) -> None:
    create = SessionCreate.model_validate(
        {
            "link": "https://meet.google.com/abc-defg-hij",
            "meeting_id": "m-1",
            "owner_id": "someone_else",
            "twin_id": "someone_else_twin",
        }
    )
    status = MemorySessionStatus()
    snapshot = build_snapshot(create, meeting_id="m-1", at=AT)
    status.seed(snapshot.model_dump(mode="json"), datetime.fromisoformat(AT))
    jobs = build_job_queue(InMemoryConnector())
    job_id = await jobs.defer_ingest(meeting_id="m-1", kind="ingest")
    async with _client(settings, jobs=jobs, status=status) as client:
        response = await client.get(
            f"/v1/jobs/{job_id}", headers={"Authorization": "Bearer owner-secret"}
        )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "api.not_found"


@pytest.mark.parametrize(("method", "path"), TWIN_OPERATIONS)
async def test_other_owner_twins_are_not_found(settings: Settings, method: str, path: str) -> None:
    persona = json.loads(PERSONA_EXAMPLE.read_text(encoding="utf-8"))
    persona.update({"owner_id": "someone_else", "twin_id": "someone_else_twin"})
    create = SessionCreate.model_validate(
        {
            "link": "https://meet.google.com/abc-defg-hij",
            "meeting_id": "m-1",
            "owner_id": "someone_else",
            "twin_id": "someone_else_twin",
            "audio": True,
            "conversation": True,
            "persona": persona,
        }
    )
    status = MemorySessionStatus()
    snapshot = build_snapshot(create, meeting_id="m-1", at=AT)
    status.seed(snapshot.model_dump(mode="json"), datetime.fromisoformat(AT))
    foreign = path.replace("demo_twin", "someone_else_twin")
    async with _client(settings, status=status) as client:
        response = await client.request(
            method.upper(),
            foreign,
            headers={"Authorization": "Bearer owner-secret"},
            json=_valid_body(method, foreign),
        )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "twin.unknown"


ADMIN_OPERATIONS: tuple[tuple[str, str], ...] = (
    ("post", "/v1/admin/memory-init"),
    ("get", "/v1/admin/check"),
    ("post", "/v1/admin/chat/turns"),
)


@pytest.mark.parametrize(("method", "path"), ADMIN_OPERATIONS)
async def test_admin_routes_reject_missing_credentials(
    settings: Settings, method: str, path: str
) -> None:
    async with _client(settings) as client:
        response = await client.request(method.upper(), path, json={} if method == "post" else None)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "api.unauthorized"


@pytest.mark.parametrize(("method", "path"), ADMIN_OPERATIONS)
async def test_admin_routes_reject_owner_principals(
    settings: Settings, method: str, path: str
) -> None:
    async with _client(settings) as client:
        response = await client.request(
            method.upper(),
            path,
            headers={"Authorization": "Bearer owner-secret"},
            json={} if method == "post" else None,
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "api.forbidden"
