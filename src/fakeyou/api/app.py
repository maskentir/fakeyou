import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, cast

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from fakeyou.api.accounts import router as accounts_router
from fakeyou.api.admin import router as admin_router
from fakeyou.api.auth import Principal, require_admin, require_owner
from fakeyou.api.calendar import router as calendar_router
from fakeyou.api.calendar_scheduler import CalendarScheduler, SchedulerPorts
from fakeyou.api.debrief import brief_router
from fakeyou.api.debrief import router as debrief_router
from fakeyou.api.decisions import router as decisions_router
from fakeyou.api.errors import error_response, http_status_for
from fakeyou.api.events import router as events_router
from fakeyou.api.google_calendar import GoogleCalendar
from fakeyou.api.memory import router as memory_router
from fakeyou.api.owner_model import router as owner_model_router
from fakeyou.api.ratelimit import FailedSignIns, RateLimiter
from fakeyou.api.reliability import router as reliability_router
from fakeyou.api.sessions import router as sessions_router
from fakeyou.api.sign_in import (
    GOOGLE_PATH,
    SIGN_IN_COOKIE,
    SIGN_IN_SECONDS,
    AuthlibGoogle,
    google_enabled,
    revoke_google_grant,
    token_cipher,
)
from fakeyou.api.sign_in import router as sign_in_router
from fakeyou.api.web import mount_web
from fakeyou.catalog.config import ConfigKey
from fakeyou.catalog.errors import ErrorCode, FakeYouError, render_error
from fakeyou.config.settings import Settings, require_secret
from fakeyou.db.accounts import create_account_store
from fakeyou.db.calendar import create_calendar_meetings
from fakeyou.db.jobs import create_job_queue
from fakeyou.db.owner_model import create_owner_model
from fakeyou.db.session_status import create_session_status
from fakeyou.transport.streams import StreamTransport

logger = logging.getLogger(__name__)

_FRAMEWORK_CODES: dict[int, ErrorCode] = {
    401: ErrorCode.API_UNAUTHORIZED,
    403: ErrorCode.API_FORBIDDEN,
    404: ErrorCode.API_NOT_FOUND,
    429: ErrorCode.API_RATE_LIMITED,
}


@dataclass(frozen=True)
class ApiDeps:
    transport: Callable[[], object] | None = None
    snapshot_store: Callable[[], object] | None = None
    now_iso: Callable[[], str] | None = None
    debrief_service: Callable[[], object] | None = None
    memory_init: Callable[[], Awaitable[None]] | None = None
    chat_turn: Callable[..., Awaitable[str]] | None = None
    test_routes: bool = False
    event_keepalive_seconds: float | None = None
    web_build: Path | None = None


def _framework_code(status: int) -> ErrorCode:
    if status in _FRAMEWORK_CODES:
        return _FRAMEWORK_CODES[status]
    if 400 <= status < 500:
        return ErrorCode.INPUT_INVALID
    return ErrorCode.INTERNAL_FAILURE


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(FakeYouError)
    async def fakeyou_error(_request: Request, error: FakeYouError) -> JSONResponse:
        status = http_status_for(error)
        return error_response(str(error.code), str(error), status=status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _error: RequestValidationError) -> JSONResponse:
        return error_response(
            str(ErrorCode.INPUT_INVALID),
            render_error(ErrorCode.INPUT_INVALID, reason="request validation failed"),
            status=400,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, error: StarletteHTTPException) -> JSONResponse:
        code = _framework_code(error.status_code)
        message = (
            render_error(ErrorCode.INPUT_INVALID, reason="request rejected")
            if code is ErrorCode.INPUT_INVALID
            else render_error(code)
        )
        return error_response(str(code), message, status=error.status_code)

    @app.exception_handler(Exception)
    async def unhandled_error(_request: Request, error: Exception) -> JSONResponse:
        logger.error("unhandled API error", exc_info=error)
        return error_response(
            str(ErrorCode.INTERNAL_FAILURE),
            render_error(ErrorCode.INTERNAL_FAILURE),
            status=500,
        )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = cast(Settings, app.state.settings)
    async with AsyncExitStack() as exits:
        store = create_session_status(settings)
        exits.push_async_callback(store.close)
        exits.push_async_callback(_close_stream_transport, app)
        app.state.session_status = store
        owner_model = create_owner_model(settings)
        exits.push_async_callback(owner_model.close)
        app.state.owner_model = owner_model
        accounts = create_account_store(settings)
        exits.push_async_callback(accounts.close)
        app.state.accounts = accounts
        jobs = create_job_queue(settings)
        exits.push_async_callback(jobs.close)
        app.state.jobs = jobs
        meetings = create_calendar_meetings(settings)
        exits.push_async_callback(meetings.close)
        app.state.calendar_meetings = meetings
        if app.state.google is not None:
            scheduler = CalendarScheduler(
                settings,
                SchedulerPorts(
                    accounts=accounts,
                    meetings=meetings,
                    sessions=store,
                    owner_models=owner_model,
                    source=GoogleCalendar(
                        settings.sign_in, settings.calendar.request_timeout_seconds
                    ),
                    cipher=app.state.token_cipher,
                ),
            )
            exits.push_async_callback(_stop, asyncio.create_task(scheduler.run_forever()))
        yield


async def _stop(task: asyncio.Task[None]) -> None:
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def _close_stream_transport(app: FastAPI) -> None:
    transport = cast(StreamTransport | None, app.state.stream_transport)
    if transport is not None:
        await transport.aclose()


def operation_id(route: APIRoute) -> str:
    return route.name


def create_app(settings: Settings, deps: ApiDeps | None = None) -> FastAPI:
    app = FastAPI(
        openapi_url="/openapi.json",
        lifespan=_lifespan,
        generate_unique_id_function=operation_id,
    )
    resolved_deps = deps if deps is not None else ApiDeps()
    app.state.settings = settings
    app.state.deps = resolved_deps
    app.state.stream_transport = None
    app.state.session_status = None
    app.state.owner_model = None
    app.state.jobs = None
    app.state.accounts = None
    app.state.calendar_meetings = None
    app.state.rate_limiter = RateLimiter(settings.api.rate_limit_per_minute)
    app.state.failed_sign_ins = FailedSignIns(settings.limits.failed_sign_ins_per_minute)
    app.state.google = None
    app.state.token_cipher = None
    app.state.grant_revoker = revoke_google_grant
    if google_enabled(settings.sign_in):
        app.state.google = AuthlibGoogle(settings.sign_in)
        app.state.token_cipher = token_cipher(settings.sign_in)
        app.add_middleware(
            SessionMiddleware,
            secret_key=require_secret(
                settings.sign_in.state_secret, ConfigKey.SIGN_IN_STATE_SECRET
            ),
            session_cookie=SIGN_IN_COOKIE,
            max_age=SIGN_IN_SECONDS,
            path=GOOGLE_PATH,
            same_site="lax",
            https_only=settings.sign_in.web_origin.startswith("https://"),
        )

    @app.get("/v1/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(sessions_router)
    app.include_router(events_router)
    app.include_router(memory_router)
    app.include_router(debrief_router)
    app.include_router(brief_router)
    app.include_router(decisions_router)
    app.include_router(admin_router)
    app.include_router(owner_model_router)
    app.include_router(sign_in_router)
    app.include_router(accounts_router)
    app.include_router(calendar_router)
    app.include_router(reliability_router)

    if resolved_deps.test_routes:

        @app.get("/v1/test/owner")
        async def test_owner(
            principal: Annotated[Principal, Depends(require_owner)],
        ) -> dict[str, str | None]:
            return {"owner_id": principal.owner_id}

        @app.get("/v1/test/admin")
        async def test_admin(
            principal: Annotated[Principal, Depends(require_admin)],
        ) -> dict[str, str | bool]:
            return {"owner_id": principal.owner_id, "is_admin": principal.is_admin}

    _install_error_handlers(app)
    mount_web(app, resolved_deps.web_build)
    return app
