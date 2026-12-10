from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import Depends, Request

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings, SignInSettings
from fakeyou.db.accounts import Account, AccountRepository, AccountStore, secret_digest

if TYPE_CHECKING:
    from fakeyou.api.ratelimit import FailedSignIns, RateLimiter


def session_cookie_name(sign_in: SignInSettings) -> str:
    if sign_in.web_origin.startswith("https://"):
        return "__Host-fakeyou_session"
    return "fakeyou_session"


def cookie_flags(sign_in: SignInSettings) -> dict[str, Any]:
    return {
        "httponly": True,
        "secure": sign_in.web_origin.startswith("https://"),
        "samesite": "lax",
    }


def _sign_in_settings(request: Request) -> SignInSettings:
    return cast(Settings, request.app.state.settings).sign_in


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True, slots=True)
class Principal:
    owner_id: str
    is_admin: bool
    credential: str | None = None

    @classmethod
    def of(cls, account: Account, credential: str | None = None) -> Principal:
        return cls(owner_id=account.account_id, is_admin=account.is_admin, credential=credential)


async def account_store(request: Request) -> AccountRepository:
    store = cast("AccountStore | None", request.app.state.accounts)
    if store is None:
        raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE)
    await store.require_current()
    return store


_Accounts = Annotated[AccountRepository, Depends(account_store)]


def _presented_token(authorization: str) -> str | None:
    scheme, separator, token = authorization.partition(" ")
    if not separator or scheme != "Bearer" or not token:
        return None
    return token


def require_web_origin(request: Request) -> None:
    if request.method in _SAFE_METHODS:
        return
    settings: Settings = request.app.state.settings
    if request.headers.get("origin") != settings.sign_in.web_origin:
        raise FakeYouError(ErrorCode.API_ORIGIN_REFUSED)


async def _presented_account(
    request: Request, accounts: AccountRepository, failures: FailedSignIns
) -> tuple[Account | None, str | None]:
    authorization = request.headers.get("authorization")
    session = request.cookies.get(session_cookie_name(_sign_in_settings(request)))
    if authorization is None and not session:
        raise FakeYouError(ErrorCode.API_UNAUTHORIZED)
    now = datetime.now(UTC)
    account: Account | None = None
    credential: str | None = None
    if authorization is not None:
        token = _presented_token(authorization)
        if token is not None:
            credential = secret_digest(token)
            account = await accounts.token_account(token, now)
    else:
        require_web_origin(request)
        credential = secret_digest(session or "")
        account = await accounts.session_account(session or "", now)
    if account is None:
        address = request.client.host if request.client is not None else "unknown"
        failures.record(address, at=time.monotonic())
    return account, credential if account is not None else None


async def _signed_in(request: Request, accounts: AccountRepository) -> Principal:
    account, credential = await _presented_account(
        request, accounts, request.app.state.failed_sign_ins
    )
    if account is None:
        raise FakeYouError(ErrorCode.API_UNAUTHORIZED)
    principal = Principal.of(account, credential)
    limiter: RateLimiter = request.app.state.rate_limiter
    limiter.check(principal, at=time.monotonic())
    return principal


async def require_owner(request: Request, accounts: _Accounts) -> Principal:
    return await _signed_in(request, accounts)


async def require_admin(request: Request, accounts: _Accounts) -> Principal:
    principal = await _signed_in(request, accounts)
    if not principal.is_admin:
        raise FakeYouError(ErrorCode.API_FORBIDDEN)
    return principal


def require_owned(principal: Principal, owner_id: str) -> None:
    if principal.owner_id != owner_id:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)


@dataclass(frozen=True, slots=True)
class OwnerContext:
    principal: Principal
    accounts: AccountRepository

    async def require_twin(self, twin_id: str, *, allow_retired: bool = False) -> None:
        twin = await self.accounts.twin(twin_id)
        if (
            twin is None
            or twin.account_id != self.principal.owner_id
            or (twin.retired_at is not None and not allow_retired)
        ):
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)


async def owner_context(
    principal: Annotated[Principal, Depends(require_owner)], accounts: _Accounts
) -> OwnerContext:
    return OwnerContext(principal, accounts)


async def admin_context(
    principal: Annotated[Principal, Depends(require_admin)], accounts: _Accounts
) -> OwnerContext:
    return OwnerContext(principal, accounts)
