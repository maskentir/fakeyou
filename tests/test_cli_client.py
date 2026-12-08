import json
from collections.abc import Callable

import httpx2
import pytest

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.auth import account_store
from fakeyou.api.owner_model import owner_model
from fakeyou.api.sessions import SessionStore
from fakeyou.api.status import session_status
from fakeyou.catalog.errors import ErrorCode
from fakeyou.catalog.exit_codes import ExitCode
from fakeyou.cli.client import (
    API_URL_VARIABLE,
    DEFAULT_API_URL,
    TOKEN_VARIABLE,
    ApiClient,
    ApiFailure,
    ClientSettings,
    api_client,
    client_settings_from_env,
)
from fakeyou.cli.diagnostics import check_api
from fakeyou.cli.sessions import SessionOptions, session_body
from fakeyou.config.settings import Settings
from tests._account_fakes import accounts_for
from tests._cli_support import TEST_OWNER_ID, TEST_TWIN_ID
from tests._session_status_fakes import MemoryOwnerModel, MemorySessionStatus

Handler = Callable[[httpx2.Request], httpx2.Response]


def _client(handler: Handler, *, token: str | None = "admin-secret") -> ApiClient:
    return ApiClient(
        base_url="http://api.test",
        token=token,
        transport=httpx2.MockTransport(handler),
    )


def _envelope(code: str, message: str, status: int) -> httpx2.Response:
    return httpx2.Response(status, json={"error": {"code": code, "message": message}})


def test_client_settings_default_to_the_local_bind_without_a_token() -> None:
    settings = client_settings_from_env({})

    assert settings == ClientSettings(base_url=DEFAULT_API_URL, token=None)


def test_client_settings_read_the_url_and_the_personal_token() -> None:
    settings = client_settings_from_env(
        {API_URL_VARIABLE: "http://api.internal:8000", TOKEN_VARIABLE: "personal-secret"}
    )

    assert (settings.base_url, settings.token) == ("http://api.internal:8000", "personal-secret")


def test_a_missing_token_is_an_input_rejection_not_a_traceback() -> None:
    settings = ClientSettings(base_url="http://api.test", token=None)

    with pytest.raises(ApiFailure) as raised:
        api_client(settings)

    assert raised.value.code == ErrorCode.API_TOKEN_MISSING
    assert raised.value.exit_code is ExitCode.INPUT_REJECTED
    assert TOKEN_VARIABLE in str(raised.value)


async def test_memory_init_posts_with_the_admin_bearer_token() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"status": "initialized"})

    async with _client(handler) as client:
        assert await client.memory_init() == {"status": "initialized"}

    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v1/admin/memory-init"
    assert seen[0].headers["authorization"] == "Bearer admin-secret"


async def test_api_error_envelope_maps_to_the_catalog_exit_code() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _envelope("meeting.unfinished_session", "meeting has an unfinished session", 409)

    async with _client(handler) as client:
        with pytest.raises(ApiFailure) as raised:
            await client.admin_check()

    assert raised.value.code == ErrorCode.MEETING_UNFINISHED_SESSION
    assert "unfinished session" in str(raised.value)
    assert "[meeting.unfinished_session]" in str(raised.value)


async def test_unknown_error_code_falls_back_to_a_plain_failure() -> None:
    def handler(_request: httpx2.Request) -> httpx2.Response:
        return _envelope("made.up_code", "something new", 418)

    async with _client(handler) as client:
        with pytest.raises(ApiFailure) as raised:
            await client.admin_check()

    assert raised.value.exit_code is ExitCode.FAILURE


async def test_unreachable_api_becomes_a_named_infra_failure() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    async with _client(handler) as client:
        with pytest.raises(ApiFailure) as raised:
            await client.health()

    assert raised.value.code == ErrorCode.API_UNREACHABLE
    assert raised.value.exit_code is ExitCode.INFRA_FAILURE
    assert "http://api.test" in str(raised.value)


async def test_chat_turn_sends_the_frozen_body_and_returns_the_reply() -> None:
    bodies: list[object] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        bodies.append(json.loads(request.content))
        return httpx2.Response(200, json={"reply": "ok"})

    async with _client(handler) as client:
        reply = await client.chat_turn(thread_id="debug-1", message="hi", memory_twin=None)

    assert reply == "ok"
    assert bodies == [{"thread_id": "debug-1", "message": "hi", "memory_twin": None}]


async def test_check_without_admin_token_only_reports_health(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.method} {request.url.path}")
        assert "authorization" not in request.headers
        return httpx2.Response(200, json={"status": "ok"})

    settings = ClientSettings(base_url="http://api.test", token=None)

    await check_api(settings, transport=httpx2.MockTransport(handler))

    assert seen == ["GET /v1/health"]
    assert '"status": "ok"' in capsys.readouterr().out


async def test_check_with_admin_token_prints_the_effective_config(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.url.path == "/v1/health":
            return httpx2.Response(200, json={"status": "ok"})
        return httpx2.Response(200, json={"identity": {"owner_id": "demo"}})

    settings = ClientSettings(base_url="http://api.test", token="a")

    await check_api(settings, transport=httpx2.MockTransport(handler))

    assert seen == ["GET /v1/health", "GET /v1/admin/check"]
    assert '"owner_id": "demo"' in capsys.readouterr().out


def test_check_rejects_a_non_http_api_url() -> None:
    with pytest.raises(ApiFailure, match="must be an http") as raised:
        client_settings_from_env({API_URL_VARIABLE: "unix:///var/run/api.sock"})

    assert raised.value.exit_code is ExitCode.INPUT_REJECTED


async def test_debrief_submits_then_polls_until_the_report_is_available(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)
    states = iter(
        [
            {"status": "missing", "review_status": "unreviewed", "cached": False, "report": None},
            {"status": "available", "review_status": "unreviewed", "cached": False, "report": {}},
        ]
    )
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(200, json=next(states))

    settings = ClientSettings(base_url="http://api.test", token="o")

    await cli_debrief.debrief_meeting(
        meeting_id="m1",
        force=False,
        settings=settings,
        transport=httpx2.MockTransport(handler),
    )

    assert seen == [
        "POST /v1/sessions/m1/debriefs",
        "GET /v1/sessions/m1/debrief",
        "GET /v1/sessions/m1/debrief",
    ]
    assert json.loads(capsys.readouterr().out) == {
        "meeting_id": "m1",
        "status": "completed",
        "review_status": "unreviewed",
        "cached": False,
    }


async def test_debrief_gives_up_fast_when_the_job_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.method} {request.url.path}")
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(
            200,
            json={
                "status": "missing",
                "review_status": "unreviewed",
                "cached": False,
                "report": None,
                "writing": False,
                "job_id": 36,
                "job_status": "failed",
            },
        )

    settings = ClientSettings(base_url="http://api.test", token="o")

    with pytest.raises(ApiFailure) as caught:
        await cli_debrief.debrief_meeting(
            meeting_id="m1",
            force=False,
            settings=settings,
            limit_seconds=30.0,
            transport=httpx2.MockTransport(handler),
        )

    assert caught.value.code == ErrorCode.API_JOB_FAILED
    assert "debrief job 36 did not succeed (failed)" in str(caught.value)
    assert seen == ["POST /v1/sessions/m1/debriefs", "GET /v1/sessions/m1/debrief"]


@pytest.mark.parametrize("job_status", ["cancelled", "aborted"])
async def test_debrief_gives_up_fast_when_the_job_was_cancelled_or_aborted(
    job_status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(
            200,
            json={
                "status": "missing",
                "review_status": "unreviewed",
                "cached": False,
                "report": None,
                "writing": False,
                "job_id": 36,
                "job_status": job_status,
            },
        )

    settings = ClientSettings(base_url="http://api.test", token="o")

    with pytest.raises(ApiFailure) as caught:
        await cli_debrief.debrief_meeting(
            meeting_id="m1",
            force=False,
            settings=settings,
            limit_seconds=30.0,
            transport=httpx2.MockTransport(handler),
        )

    assert caught.value.code == ErrorCode.API_JOB_FAILED
    assert f"({job_status})" in str(caught.value)


async def test_debrief_fails_fast_when_the_job_succeeded_without_a_servable_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(
            200,
            json={
                "status": "stale",
                "review_status": "unreviewed",
                "cached": False,
                "report": None,
                "writing": False,
                "job_id": 36,
                "job_status": "succeeded",
            },
        )

    settings = ClientSettings(base_url="http://api.test", token="o")

    with pytest.raises(ApiFailure) as caught:
        await cli_debrief.debrief_meeting(
            meeting_id="m1",
            force=False,
            settings=settings,
            limit_seconds=30.0,
            transport=httpx2.MockTransport(handler),
        )

    assert caught.value.code == ErrorCode.DEBRIEF_FAILED
    assert "stale" in str(caught.value)


async def test_debrief_accepts_a_source_expired_report(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(
            200,
            json={
                "status": "source_expired",
                "review_status": "unreviewed",
                "cached": True,
                "report": {},
                "writing": False,
                "job_id": 36,
                "job_status": "succeeded",
            },
        )

    settings = ClientSettings(base_url="http://api.test", token="o")

    await cli_debrief.debrief_meeting(
        meeting_id="m1",
        force=False,
        settings=settings,
        limit_seconds=30.0,
        transport=httpx2.MockTransport(handler),
    )

    assert json.loads(capsys.readouterr().out)["status"] == "completed"


async def test_debrief_gives_up_with_a_named_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeyou.cli.debrief as cli_debrief

    monkeypatch.setattr(cli_debrief, "DEBRIEF_POLL_INTERVAL_SECONDS", 0.0)

    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.method == "POST":
            return httpx2.Response(202, json={"meeting_id": "m1", "status": "queued"})
        return httpx2.Response(
            200,
            json={
                "status": "missing",
                "review_status": "unreviewed",
                "cached": False,
                "report": None,
            },
        )

    settings = ClientSettings(base_url="http://api.test", token="o")

    with pytest.raises(ApiFailure) as caught:
        await cli_debrief.debrief_meeting(
            meeting_id="m1",
            force=False,
            settings=settings,
            limit_seconds=0.0,
            transport=httpx2.MockTransport(handler),
        )

    assert caught.value.code == ErrorCode.API_JOB_TIMEOUT


async def test_the_cli_session_commands_are_accepted_by_the_real_api(settings: Settings) -> None:
    repository = MemorySessionStatus()
    app = create_app(
        settings,
        ApiDeps(
            snapshot_store=lambda: SessionStore(repository),
        ),
    )
    app.dependency_overrides[session_status] = lambda: repository
    app.dependency_overrides[owner_model] = lambda: MemoryOwnerModel()
    app.dependency_overrides[account_store] = lambda: accounts_for(
        TEST_OWNER_ID, (TEST_TWIN_ID,), "owner-secret"
    )
    body = session_body(
        SessionOptions(
            link="https://meet.google.com/abc-defg-hij",
            meeting_id="contract-1",
            owner_id=TEST_OWNER_ID,
            twin_id=TEST_TWIN_ID,
        )
    )

    async with ApiClient(
        base_url="http://testserver",
        token="owner-secret",
        transport=httpx2.ASGITransport(app=app),
    ) as client:
        created = await client.create_session(body)
        joined = await client.join_session("contract-1")
        stopped = await client.stop_session("contract-1")
        listed = await client.list_sessions()
        status = await client.get_session("contract-1")

    assert (created["phase"], joined["phase"], stopped["phase"]) == ("created",) * 3
    assert (created["desired_state"], joined["desired_state"], stopped["desired_state"]) == (
        "created",
        "joined",
        "stopped",
    )
    assert [session["meeting_id"] for session in listed] == ["contract-1"]
    assert status["meeting_id"] == "contract-1"
