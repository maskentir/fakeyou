from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from fakeyou.cli.output import emit_json
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import Account, AccountStore, NewAccount, create_account_store


def _account_view(account: Account) -> dict[str, object]:
    return {
        "account_id": account.account_id,
        "email": account.email,
        "display_name": account.display_name,
        "is_admin": account.is_admin,
        "signed_in": account.google_subject is not None,
    }


@asynccontextmanager
async def _store(settings: Settings) -> AsyncIterator[AccountStore]:
    store = create_account_store(settings)
    try:
        await store.require_current()
        yield store
    finally:
        await store.close()


async def register_account(settings: Settings, account: NewAccount) -> None:
    async with _store(settings) as store:
        emit_json(_account_view(await store.create_account(account, datetime.now(UTC))))


async def set_account_admin(settings: Settings, account_id: str, *, is_admin: bool) -> None:
    async with _store(settings) as store:
        emit_json(_account_view(await store.set_admin(account_id, is_admin=is_admin)))


async def add_account_twin(
    settings: Settings, account_id: str, twin_id: str, display_name: str
) -> None:
    async with _store(settings) as store:
        twin = await store.create_twin(account_id, twin_id, display_name, datetime.now(UTC))
    emit_json({"twin_id": twin.twin_id, "account_id": twin.account_id, "name": twin.display_name})


async def issue_account_token(settings: Settings, account_id: str, name: str) -> None:
    async with _store(settings) as store:
        token, secret = await store.issue_token(account_id, name, datetime.now(UTC))
    emit_json({"token_id": token.token_id, "account_id": token.account_id, "token": secret})
