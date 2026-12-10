from datetime import UTC, date, datetime, timedelta
from typing import Annotated, cast
from uuid import uuid4

from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from fakeyou.api.auth import (
    OwnerContext,
    Principal,
    account_store,
    cookie_flags,
    owner_context,
    require_admin,
    require_owner,
    session_cookie_name,
)
from fakeyou.api.calendar import release_calendar
from fakeyou.api.limits import USAGE_LABELS, Spender, daily_limit
from fakeyou.api.schemas import JoinProfile
from fakeyou.api.session_start import check_request
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import Account, AccountRepository, NewAccount, UsageKind
from fakeyou.foundation.language import SpokenLanguage

_IDENTIFIER = rf"^{IDENTIFIER_BODY}$"
INVITE_LIFETIME = timedelta(days=7)
_Name = Annotated[str, Field(min_length=1, max_length=120)]


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)


class AccountView(_View):
    account_id: str
    email: str
    display_name: str
    is_admin: bool
    signed_in: bool
    created_at: datetime
    last_login_at: datetime | None

    @classmethod
    def of(cls, account: Account) -> "AccountView":
        return cls(
            account_id=account.account_id,
            email=account.email,
            display_name=account.display_name,
            is_admin=account.is_admin,
            signed_in=account.google_subject is not None,
            created_at=account.created_at,
            last_login_at=account.last_login_at,
        )


class TwinView(_View):
    twin_id: str
    display_name: str
    created_at: datetime


class TokenView(_View):
    token_id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class IssuedTokenView(_View):
    token: TokenView
    secret: str


class InvitationView(_View):
    account: AccountView
    invite_url: str
    expires_at: datetime


class MeView(_View):
    account: AccountView
    twins: list[TwinView]
    meeting_language: SpokenLanguage


class UsageItemView(_View):
    kind: UsageKind
    used: int
    limit: int


class UsageView(_View):
    day: date
    limited: bool
    items: list[UsageItemView]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class TwinCreate(_Body):
    display_name: _Name


class TokenCreate(_Body):
    name: _Name


class AccountCreate(_Body):
    email: str
    display_name: _Name
    is_admin: bool = False


class AdminFlag(_Body):
    is_admin: bool


_Owner = Annotated[Principal, Depends(require_owner)]
_Admin = Annotated[Principal, Depends(require_admin)]
_Accounts = Annotated[AccountRepository, Depends(account_store)]
_TwinId = Annotated[str, Path(pattern=_IDENTIFIER)]
_TokenId = Annotated[str, Path(pattern=_IDENTIFIER)]
_AccountId = Annotated[str, Path(pattern=_IDENTIFIER)]

router = APIRouter(tags=["accounts"])


def _now() -> datetime:
    return datetime.now(UTC)


def _settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


async def _account(accounts: AccountRepository, account_id: str) -> Account:
    account = await accounts.account(account_id)
    if account is None:
        raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
    return account


@router.get("/v1/me", response_model=MeView)
async def me(principal: _Owner, accounts: _Accounts, request: Request) -> MeView:
    account = await _account(accounts, principal.owner_id)
    twins = await accounts.twins(principal.owner_id)
    return MeView(
        account=AccountView.of(account),
        twins=[TwinView.model_validate(twin) for twin in twins],
        meeting_language=_settings(request).speech.language,
    )


@router.get("/v1/me/usage", response_model=UsageView)
async def read_usage(spender: Spender, accounts: _Accounts) -> UsageView:
    today = datetime.now(UTC).date()
    counts = await accounts.usage_on(spender.principal.owner_id, today)
    return UsageView(
        day=today,
        limited=not spender.principal.is_admin,
        items=[
            UsageItemView(
                kind=kind, used=counts.get(kind, 0), limit=daily_limit(spender.limits, kind)
            )
            for kind in USAGE_LABELS
        ],
    )


@router.delete("/v1/me/credentials", status_code=204)
async def revoke_credentials(request: Request, principal: _Owner, accounts: _Accounts) -> Response:
    await release_calendar(request, accounts, principal.owner_id)
    await accounts.revoke_credentials(principal.owner_id, _now())
    response = Response(status_code=204)
    sign_in = cast(Settings, request.app.state.settings).sign_in
    response.delete_cookie(session_cookie_name(sign_in), **cookie_flags(sign_in))
    return response


@router.get("/v1/twins", response_model=list[TwinView])
async def list_twins(principal: _Owner, accounts: _Accounts) -> list[TwinView]:
    return [TwinView.model_validate(twin) for twin in await accounts.twins(principal.owner_id)]


@router.post("/v1/twins", status_code=201, response_model=TwinView)
async def add_twin(
    body: TwinCreate, principal: _Owner, accounts: _Accounts, spender: Spender
) -> TwinView:
    twin_id = f"twin_{uuid4().hex[:16]}"
    if principal.is_admin:
        twin = await accounts.create_twin(principal.owner_id, twin_id, body.display_name, _now())
    else:
        twin = await accounts.create_twin_within(
            principal.owner_id,
            twin_id,
            body.display_name,
            _now(),
            limit=spender.limits.twins_per_account,
        )
    return TwinView.model_validate(twin)


@router.delete("/v1/twins/{twin_id}", response_model=TwinView)
async def retire_twin(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> TwinView:
    retired = await owner.accounts.retire_twin(owner.principal.owner_id, twin_id, _now())
    return TwinView.model_validate(retired)


PROFILE_CHECK_LINK = "https://meet.google.com/aaa-bbbb-ccc"


@router.get("/v1/twins/{twin_id}/join-profile", response_model=JoinProfile)
async def read_join_profile(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> JoinProfile:
    await owner.require_twin(twin_id, allow_retired=True)
    twin = await owner.accounts.twin(twin_id)
    if twin is None or twin.join_profile is None:
        raise FakeYouError(ErrorCode.TWIN_JOIN_PROFILE_MISSING, twin_id=twin_id)
    return JoinProfile.stored(twin_id, twin.join_profile)


@router.put("/v1/twins/{twin_id}/join-profile", response_model=JoinProfile)
async def save_join_profile(
    twin_id: _TwinId, body: JoinProfile, request: Request, spender: Spender
) -> JoinProfile:
    owner_id = spender.principal.owner_id
    await spender.owner.require_twin(twin_id)
    settings = _settings(request)
    if body.persona.language != settings.speech.language:
        raise FakeYouError(ErrorCode.MEETING_PERSONA_LANGUAGE_MISMATCH)
    checked = body.request_for(
        link=PROFILE_CHECK_LINK, meeting_id=None, owner_id=owner_id, twin_id=twin_id
    )
    longest = settings.meeting.session_duration_seconds
    await check_request(spender, checked, longest)
    await spender.owner.accounts.set_join_profile(owner_id, twin_id, body.model_dump(mode="json"))
    return body


@router.delete("/v1/twins/{twin_id}/join-profile", status_code=204)
async def drop_join_profile(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> Response:
    await owner.require_twin(twin_id)
    await owner.accounts.set_join_profile(owner.principal.owner_id, twin_id, None)
    return Response(status_code=204)


@router.get("/v1/tokens", response_model=list[TokenView])
async def list_tokens(principal: _Owner, accounts: _Accounts) -> list[TokenView]:
    return [TokenView.model_validate(token) for token in await accounts.tokens(principal.owner_id)]


@router.post("/v1/tokens", status_code=201, response_model=IssuedTokenView)
async def issue_token(body: TokenCreate, principal: _Owner, accounts: _Accounts) -> IssuedTokenView:
    token, secret = await accounts.issue_token(
        principal.owner_id, body.name, _now(), authorized_by=principal.credential
    )
    return IssuedTokenView(token=TokenView.model_validate(token), secret=secret)


@router.delete("/v1/tokens/{token_id}", response_model=TokenView)
async def revoke_token(token_id: _TokenId, principal: _Owner, accounts: _Accounts) -> TokenView:
    revoked = await accounts.revoke_token(principal.owner_id, token_id, _now())
    return TokenView.model_validate(revoked)


@router.get("/v1/admin/accounts", response_model=list[AccountView])
async def list_accounts(_admin: _Admin, accounts: _Accounts) -> list[AccountView]:
    return [AccountView.of(account) for account in await accounts.accounts()]


@router.post("/v1/admin/accounts", status_code=201, response_model=InvitationView)
async def invite_account(
    body: AccountCreate, request: Request, _admin: _Admin, accounts: _Accounts
) -> InvitationView:
    now = _now()
    account, secret = await accounts.invite_account(
        NewAccount(f"acct_{uuid4().hex[:16]}", body.email, body.display_name, body.is_admin),
        now,
        INVITE_LIFETIME,
    )
    invite_url = request.url_for("google_start").include_query_params(invite=secret)
    return InvitationView(
        account=AccountView.of(account),
        invite_url=str(invite_url),
        expires_at=now + INVITE_LIFETIME,
    )


@router.put("/v1/admin/accounts/{account_id}/admin", response_model=AccountView)
async def set_account_admin(
    account_id: _AccountId, body: AdminFlag, _admin: _Admin, accounts: _Accounts
) -> AccountView:
    return AccountView.of(await accounts.set_admin(account_id, is_admin=body.is_admin))
