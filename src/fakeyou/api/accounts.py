from datetime import UTC, datetime
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, ConfigDict, Field

from fakeyou.api.auth import (
    OwnerContext,
    Principal,
    account_store,
    owner_context,
    require_admin,
    require_owner,
)
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY
from fakeyou.db.accounts import Account, AccountRepository, NewAccount

_IDENTIFIER = rf"^{IDENTIFIER_BODY}$"
_Name = Annotated[str, Field(min_length=1, max_length=120)]


class _View(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)


class AccountView(_View):
    account_id: str
    email: str
    display_name: str
    is_admin: bool
    created_at: datetime
    last_login_at: datetime | None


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


class MeView(_View):
    account: AccountView
    twins: list[TwinView]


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


async def _account(accounts: AccountRepository, account_id: str) -> Account:
    account = await accounts.account(account_id)
    if account is None:
        raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
    return account


@router.get("/v1/me", response_model=MeView)
async def me(principal: _Owner, accounts: _Accounts) -> MeView:
    account = await _account(accounts, principal.owner_id)
    twins = await accounts.twins(principal.owner_id)
    return MeView(
        account=AccountView.model_validate(account),
        twins=[TwinView.model_validate(twin) for twin in twins],
    )


@router.get("/v1/twins", response_model=list[TwinView])
async def list_twins(principal: _Owner, accounts: _Accounts) -> list[TwinView]:
    return [TwinView.model_validate(twin) for twin in await accounts.twins(principal.owner_id)]


@router.post("/v1/twins", status_code=201, response_model=TwinView)
async def add_twin(body: TwinCreate, principal: _Owner, accounts: _Accounts) -> TwinView:
    twin = await accounts.create_twin(
        principal.owner_id, f"twin_{uuid4().hex[:16]}", body.display_name, _now()
    )
    return TwinView.model_validate(twin)


@router.delete("/v1/twins/{twin_id}", response_model=TwinView)
async def retire_twin(
    twin_id: _TwinId, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> TwinView:
    retired = await owner.accounts.retire_twin(owner.principal.owner_id, twin_id, _now())
    return TwinView.model_validate(retired)


@router.get("/v1/tokens", response_model=list[TokenView])
async def list_tokens(principal: _Owner, accounts: _Accounts) -> list[TokenView]:
    return [TokenView.model_validate(token) for token in await accounts.tokens(principal.owner_id)]


@router.post("/v1/tokens", status_code=201, response_model=IssuedTokenView)
async def issue_token(body: TokenCreate, principal: _Owner, accounts: _Accounts) -> IssuedTokenView:
    token, secret = await accounts.issue_token(principal.owner_id, body.name, _now())
    return IssuedTokenView(token=TokenView.model_validate(token), secret=secret)


@router.delete("/v1/tokens/{token_id}", response_model=TokenView)
async def revoke_token(token_id: _TokenId, principal: _Owner, accounts: _Accounts) -> TokenView:
    revoked = await accounts.revoke_token(principal.owner_id, token_id, _now())
    return TokenView.model_validate(revoked)


@router.get("/v1/admin/accounts", response_model=list[AccountView])
async def list_accounts(_admin: _Admin, accounts: _Accounts) -> list[AccountView]:
    return [AccountView.model_validate(account) for account in await accounts.accounts()]


@router.post("/v1/admin/accounts", status_code=201, response_model=AccountView)
async def invite_account(body: AccountCreate, _admin: _Admin, accounts: _Accounts) -> AccountView:
    account = NewAccount(
        f"acct_{uuid4().hex[:16]}", body.email, body.display_name, is_admin=body.is_admin
    )
    return AccountView.model_validate(await accounts.create_account(account, _now()))


@router.put("/v1/admin/accounts/{account_id}/admin", response_model=AccountView)
async def set_account_admin(
    account_id: _AccountId, body: AdminFlag, admin: _Admin, accounts: _Accounts
) -> AccountView:
    if account_id == admin.owner_id and not body.is_admin:
        raise FakeYouError(ErrorCode.ACCOUNT_INVALID, reason="an admin cannot drop their own flag")
    return AccountView.model_validate(await accounts.set_admin(account_id, is_admin=body.is_admin))
