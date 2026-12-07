from datetime import UTC, datetime, timedelta
from typing import Annotated, Protocol, cast
from uuid import uuid4

from authlib.integrations.starlette_client import OAuth, OAuthError, StarletteOAuth2App
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, ValidationError

from fakeyou.api.auth import SESSION_COOKIE, Principal, account_store, require_owner
from fakeyou.catalog.config import ConfigKey
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings, SignInSettings, require_secret
from fakeyou.db.accounts import Account, AccountRepository, NewAccount

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"
SIGN_IN_COOKIE = "fakeyou_sign_in"
SIGN_IN_SECONDS = 600


class GoogleIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str
    email: str
    email_verified: bool
    name: str


class _GoogleClaims(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    sub: str
    email: str
    email_verified: bool = False
    name: str | None = None


class GoogleSignIn(Protocol):
    async def redirect(self, request: Request) -> Response: ...

    async def identity(self, request: Request) -> GoogleIdentity: ...


class AuthlibGoogle:
    def __init__(self, sign_in: SignInSettings) -> None:
        self._redirect_url = sign_in.google_redirect_url
        self._client = cast(
            StarletteOAuth2App,
            OAuth().register(
                "google",
                client_id=sign_in.google_client_id,
                client_secret=require_secret(
                    sign_in.google_client_secret, ConfigKey.SIGN_IN_GOOGLE_CLIENT_SECRET
                ),
                server_metadata_url=GOOGLE_METADATA_URL,
                client_kwargs={"scope": "openid email profile", "code_challenge_method": "S256"},
            ),
        )

    async def redirect(self, request: Request) -> Response:
        return cast(Response, await self._client.authorize_redirect(request, self._redirect_url))

    async def identity(self, request: Request) -> GoogleIdentity:
        try:
            token = await self._client.authorize_access_token(request)
        except OAuthError as error:
            raise FakeYouError(ErrorCode.AUTH_GOOGLE_FAILED, reason=error.error) from None
        try:
            claims = _GoogleClaims.model_validate(token.get("userinfo"))
        except ValidationError:
            raise FakeYouError(ErrorCode.AUTH_GOOGLE_FAILED, reason="id_token claims") from None
        return GoogleIdentity(
            subject=claims.sub,
            email=claims.email,
            email_verified=claims.email_verified,
            name=claims.name or claims.email,
        )


def google_enabled(sign_in: SignInSettings) -> bool:
    return bool(sign_in.google_client_id)


def google_sign_in(request: Request) -> GoogleSignIn:
    google = cast("GoogleSignIn | None", request.app.state.google)
    if google is None:
        raise FakeYouError(ErrorCode.AUTH_GOOGLE_DISABLED)
    return google


async def signed_in_account(
    accounts: AccountRepository, identity: GoogleIdentity, at: datetime
) -> Account:
    if not identity.email_verified:
        raise FakeYouError(ErrorCode.AUTH_EMAIL_UNVERIFIED)
    account = await accounts.account_by_subject(identity.subject)
    if account is None:
        account = await accounts.account_by_email(identity.email)
    if account is None:
        account = await accounts.create_account(
            NewAccount(f"acct_{uuid4().hex[:16]}", identity.email, identity.name), at
        )
        await accounts.create_twin(
            account.account_id, f"twin_{uuid4().hex[:16]}", account.display_name, at
        )
    return await accounts.record_sign_in(account.account_id, identity.subject, at)


router = APIRouter(prefix="/v1/auth", tags=["auth"])

_Accounts = Annotated[AccountRepository, Depends(account_store)]
_Google = Annotated[GoogleSignIn, Depends(google_sign_in)]


def _sign_in(request: Request) -> SignInSettings:
    return cast(Settings, request.app.state.settings).sign_in


@router.get("/google/start")
async def google_start(request: Request, google: _Google) -> Response:
    return await google.redirect(request)


@router.get("/google/callback")
async def google_callback(request: Request, google: _Google, accounts: _Accounts) -> Response:
    sign_in = _sign_in(request)
    now = datetime.now(UTC)
    account = await signed_in_account(accounts, await google.identity(request), now)
    lifetime = timedelta(days=sign_in.session_days)
    secret = await accounts.open_session(account.account_id, now, lifetime)
    response = RedirectResponse(sign_in.web_origin, status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        secret,
        max_age=int(lifetime.total_seconds()),
        httponly=True,
        secure=True,
        samesite="lax",
    )
    return response


@router.post("/logout", status_code=204)
async def logout(
    request: Request, _principal: Annotated[Principal, Depends(require_owner)], accounts: _Accounts
) -> Response:
    session = request.cookies.get(SESSION_COOKIE)
    if session:
        await accounts.revoke_session(session, datetime.now(UTC))
    response = Response(status_code=204)
    response.delete_cookie(SESSION_COOKIE, httponly=True, secure=True, samesite="lax")
    return response
