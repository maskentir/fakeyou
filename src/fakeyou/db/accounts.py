from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, Protocol, cast, get_args

from sqlalchemy import delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import DisconnectionError, IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.orm import aliased

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.engine import configured_url, create_async_engine_for_url, require_url
from fakeyou.db.schema import require_current_on
from fakeyou.db.tables import (
    account_usage,
    accounts,
    api_tokens,
    calendar_connections,
    meeting_sessions,
    oauth_states,
    owner_lock,
    twins,
    web_sessions,
)
from fakeyou.foundation.taxonomy import TERMINAL_PHASES

TOKEN_PREFIX = "fyt_"
SESSION_PREFIX = "fys_"
INVITE_PREFIX = "fyi_"

UsageKind = Literal["meeting", "debrief", "answer", "lineage", "ingestion", "reembed"]


@dataclass(frozen=True, slots=True)
class Account:
    account_id: str
    email: str
    display_name: str
    is_admin: bool
    google_subject: str | None
    created_at: datetime
    last_login_at: datetime | None


@dataclass(frozen=True, slots=True)
class Twin:
    twin_id: str
    account_id: str
    display_name: str
    created_at: datetime
    retired_at: datetime | None
    join_profile: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class CalendarConnection:
    account_id: str
    refresh_token: bytes
    scopes: str
    connected_at: datetime
    auto_join: bool
    twin_id: str | None
    last_synced_at: datetime | None
    last_error: str | None
    last_attempt_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ApiToken:
    token_id: str
    account_id: str
    name: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


EMAIL_SHAPE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"


def _named(value: str, what: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise FakeYouError(ErrorCode.ACCOUNT_INVALID, reason=f"{what} is empty")
    return stripped


@dataclass(frozen=True, slots=True)
class OAuthStateRecord:
    state: str
    data: dict[str, Any]
    invite: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class NewAccount:
    account_id: str
    email: str
    display_name: str
    is_admin: bool = False

    def __post_init__(self) -> None:
        email = self.email.strip().casefold()
        if EMAIL_SHAPE.fullmatch(email) is None:
            raise FakeYouError(ErrorCode.ACCOUNT_INVALID, reason="email is not an address")
        object.__setattr__(self, "email", email)
        object.__setattr__(self, "display_name", _named(self.display_name, "display name"))


def _violation(error: IntegrityError) -> str | None:
    sqlstate = getattr(error.orig, "sqlstate", None)
    return sqlstate if isinstance(sqlstate, str) else None


def secret_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def fresh_secret(prefix: str) -> str:
    return prefix + secrets.token_urlsafe(32)


class AccountRepository(Protocol):
    async def create_account(self, account: NewAccount, at: datetime) -> Account: ...

    async def account(self, account_id: str) -> Account | None: ...

    async def account_by_email(self, email: str) -> Account | None: ...

    async def account_by_subject(self, subject: str) -> Account | None: ...

    async def record_sign_in(self, account_id: str, subject: str, at: datetime) -> Account: ...

    async def create_signed_in_account(
        self, account: NewAccount, *, subject: str, twin_id: str, at: datetime
    ) -> Account: ...

    async def set_admin(self, account_id: str, *, is_admin: bool) -> Account: ...

    async def accounts(self) -> list[Account]: ...

    async def create_twin(
        self, account_id: str, twin_id: str, display_name: str, at: datetime
    ) -> Twin: ...

    async def create_twin_within(
        self, account_id: str, twin_id: str, display_name: str, at: datetime, *, limit: int
    ) -> Twin: ...

    async def twins(self, account_id: str) -> list[Twin]: ...

    async def twin(self, twin_id: str) -> Twin | None: ...

    async def retire_twin(self, account_id: str, twin_id: str, at: datetime) -> Twin: ...

    async def issue_token(
        self, account_id: str, name: str, at: datetime, *, authorized_by: str | None = None
    ) -> tuple[ApiToken, str]: ...

    async def tokens(self, account_id: str) -> list[ApiToken]: ...

    async def revoke_token(self, account_id: str, token_id: str, at: datetime) -> ApiToken: ...

    async def token_account(self, secret: str, at: datetime) -> Account | None: ...

    async def open_session(self, account_id: str, at: datetime, lifetime: timedelta) -> str: ...

    async def session_account(self, secret: str, at: datetime) -> Account | None: ...

    async def revoke_session(self, secret: str, at: datetime) -> None: ...

    async def store_oauth_state(
        self, state: str, data: dict[str, Any], invite: str | None, at: datetime
    ) -> None: ...

    async def pop_oauth_state(
        self, state: str, at: datetime, max_age: timedelta
    ) -> OAuthStateRecord | None: ...

    async def invite_account(
        self, account: NewAccount, at: datetime, lifetime: timedelta
    ) -> tuple[Account, str]: ...

    async def invited_account(self, secret: str, at: datetime) -> Account | None: ...

    async def revoke_credentials(self, account_id: str, at: datetime) -> None: ...

    async def spend_allowance(
        self, account_id: str, kind: UsageKind, day: date, limit: int
    ) -> bool: ...

    async def usage_on(self, account_id: str, day: date) -> dict[UsageKind, int]: ...

    async def connect_calendar(
        self, account_id: str, refresh_token: bytes, scopes: str, at: datetime
    ) -> CalendarConnection: ...

    async def calendar(self, account_id: str) -> CalendarConnection | None: ...

    async def set_calendar(
        self, account_id: str, *, auto_join: bool, twin_id: str | None
    ) -> CalendarConnection: ...

    async def forget_calendar(self, account_id: str) -> None: ...

    async def auto_join_calendars(self) -> list[CalendarConnection]: ...

    async def record_calendar_sync(
        self, account_id: str, at: datetime, error: str | None
    ) -> None: ...

    async def set_join_profile(
        self, account_id: str, twin_id: str, profile: dict[str, Any] | None
    ) -> Twin: ...


def _account(row: RowMapping) -> Account:
    return Account(
        account_id=row["account_id"],
        email=row["email"],
        display_name=row["display_name"],
        is_admin=row["is_admin"],
        google_subject=row["google_subject"],
        created_at=row["created_at"],
        last_login_at=row["last_login_at"],
    )


def _calendar(row: RowMapping) -> CalendarConnection:
    return CalendarConnection(
        account_id=row["account_id"],
        refresh_token=row["refresh_token"],
        scopes=row["scopes"],
        connected_at=row["connected_at"],
        auto_join=row["auto_join"],
        twin_id=row["twin_id"],
        last_synced_at=row["last_synced_at"],
        last_error=row["last_error"],
        last_attempt_at=row["last_attempt_at"],
    )


def _twin(row: RowMapping) -> Twin:
    return Twin(
        twin_id=row["twin_id"],
        account_id=row["account_id"],
        display_name=row["display_name"],
        created_at=row["created_at"],
        retired_at=row["retired_at"],
        join_profile=row["join_profile"],
    )


def _token(row: RowMapping) -> ApiToken:
    return ApiToken(
        token_id=row["token_id"],
        account_id=row["account_id"],
        name=row["name"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
    )


@contextmanager
def _reachable() -> Iterator[None]:
    try:
        yield
    except (OperationalError, DisconnectionError) as error:
        raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE) from error


class AccountStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._schema_current = False

    async def close(self) -> None:
        await self._engine.dispose()

    async def require_current(self) -> None:
        if self._schema_current:
            return
        with _reachable():
            async with self._engine.connect() as connection:
                await connection.run_sync(require_current_on)
        self._schema_current = True

    async def create_account(self, account: NewAccount, at: datetime) -> Account:
        statement = (
            accounts.insert()
            .values(
                account_id=account.account_id,
                email=account.email,
                display_name=account.display_name,
                is_admin=account.is_admin,
                created_at=at,
            )
            .returning(accounts)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_EXISTS) from None
        return _account(row)

    async def _one_account(self, column: str, value: str) -> Account | None:
        statement = select(accounts).where(accounts.c[column] == value)
        with _reachable():
            async with self._engine.connect() as connection:
                row = (await connection.execute(statement)).mappings().first()
        return _account(row) if row is not None else None

    async def account(self, account_id: str) -> Account | None:
        return await self._one_account("account_id", account_id)

    async def account_by_email(self, email: str) -> Account | None:
        return await self._one_account("email", email.strip().casefold())

    async def account_by_subject(self, subject: str) -> Account | None:
        return await self._one_account("google_subject", subject)

    async def _update_account(self, account_id: str, **values: object) -> Account:
        statement = (
            update(accounts)
            .where(accounts.c.account_id == account_id)
            .values(**values)
            .returning(accounts)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is None:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
        return _account(row)

    async def record_sign_in(self, account_id: str, subject: str, at: datetime) -> Account:
        statement = (
            update(accounts)
            .where(
                accounts.c.account_id == account_id,
                or_(accounts.c.google_subject.is_(None), accounts.c.google_subject == subject),
            )
            .values(
                google_subject=subject,
                last_login_at=at,
                invite_sha256=None,
                invite_expires_at=None,
            )
            .returning(accounts)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(statement)).mappings().first()
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_SUBJECT_MISMATCH) from None
        if row is not None:
            return _account(row)
        if await self.account(account_id) is None:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
        raise FakeYouError(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)

    async def create_signed_in_account(
        self, account: NewAccount, *, subject: str, twin_id: str, at: datetime
    ) -> Account:
        created = (
            accounts.insert()
            .values(
                account_id=account.account_id,
                email=account.email,
                display_name=account.display_name,
                is_admin=account.is_admin,
                google_subject=subject,
                created_at=at,
                last_login_at=at,
            )
            .returning(accounts)
        )
        twin = twins.insert().values(
            twin_id=twin_id,
            account_id=account.account_id,
            display_name=_named(account.display_name, "twin name"),
            created_at=at,
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(created)).mappings().one()
                    await connection.execute(twin)
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_EXISTS) from None
        return _account(row)

    async def set_admin(self, account_id: str, *, is_admin: bool) -> Account:
        if is_admin:
            return await self._update_account(account_id, is_admin=True)
        others = aliased(accounts)
        another_admin = exists().where(others.c.is_admin, others.c.account_id != account_id)
        statement = (
            update(accounts)
            .where(accounts.c.account_id == account_id, or_(~accounts.c.is_admin, another_admin))
            .values(is_admin=False)
            .returning(accounts)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is not None:
            return _account(row)
        if await self.account(account_id) is None:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
        raise FakeYouError(ErrorCode.ACCOUNT_INVALID, reason="the last admin keeps the flag")

    async def accounts(self) -> list[Account]:
        statement = select(accounts).order_by(accounts.c.created_at, accounts.c.account_id)
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_account(row) for row in rows]

    async def create_twin(
        self, account_id: str, twin_id: str, display_name: str, at: datetime
    ) -> Twin:
        statement = (
            twins.insert()
            .values(
                twin_id=twin_id,
                account_id=account_id,
                display_name=_named(display_name, "twin name"),
                created_at=at,
            )
            .returning(twins)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError as error:
            if _violation(error) == FOREIGN_KEY_VIOLATION:
                raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id) from None
            raise FakeYouError(ErrorCode.TWIN_EXISTS, twin_id=twin_id) from None
        return _twin(row)

    async def create_twin_within(
        self, account_id: str, twin_id: str, display_name: str, at: datetime, *, limit: int
    ) -> Twin:
        active = (
            select(func.count())
            .select_from(twins)
            .where(twins.c.account_id == account_id, twins.c.retired_at.is_(None))
        )
        statement = (
            twins.insert()
            .values(
                twin_id=twin_id,
                account_id=account_id,
                display_name=_named(display_name, "twin name"),
                created_at=at,
            )
            .returning(twins)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    await connection.execute(owner_lock(account_id))
                    if (await connection.execute(active)).scalar_one() >= limit:
                        raise FakeYouError(
                            ErrorCode.ACCOUNT_LIMIT_REACHED, limit=f"{limit} twins per account"
                        )
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError as error:
            if _violation(error) == FOREIGN_KEY_VIOLATION:
                raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id) from None
            raise FakeYouError(ErrorCode.TWIN_EXISTS, twin_id=twin_id) from None
        return _twin(row)

    async def twins(self, account_id: str) -> list[Twin]:
        statement = (
            select(twins)
            .where(twins.c.account_id == account_id, twins.c.retired_at.is_(None))
            .order_by(twins.c.created_at, twins.c.twin_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_twin(row) for row in rows]

    async def twin(self, twin_id: str) -> Twin | None:
        statement = select(twins).where(twins.c.twin_id == twin_id)
        with _reachable():
            async with self._engine.connect() as connection:
                row = (await connection.execute(statement)).mappings().first()
        return _twin(row) if row is not None else None

    async def retire_twin(self, account_id: str, twin_id: str, at: datetime) -> Twin:
        statement = (
            update(twins)
            .where(
                twins.c.twin_id == twin_id,
                twins.c.account_id == account_id,
                twins.c.retired_at.is_(None),
            )
            .values(retired_at=at)
            .returning(twins)
        )
        unchosen = (
            update(calendar_connections)
            .where(calendar_connections.c.twin_id == twin_id)
            .values(twin_id=None)
        )
        stopped = (
            update(meeting_sessions)
            .where(
                meeting_sessions.c.owner_id == account_id,
                meeting_sessions.c.payload["twin_id"].astext == twin_id,
                meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
                meeting_sessions.c.desired_state != "stopped",
            )
            .values(desired_state="stopped", updated_at=at)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(owner_lock(account_id))
                row = (await connection.execute(statement)).mappings().first()
                if row is not None:
                    await connection.execute(unchosen)
                    await connection.execute(stopped)
        if row is None:
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)
        return _twin(row)

    async def auto_join_calendars(self) -> list[CalendarConnection]:
        statement = (
            select(calendar_connections)
            .where(calendar_connections.c.auto_join)
            .order_by(calendar_connections.c.account_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_calendar(row) for row in rows]

    async def record_calendar_sync(self, account_id: str, at: datetime, error: str | None) -> None:
        values: dict[str, object] = {"last_error": error, "last_attempt_at": at}
        if error is None:
            values["last_synced_at"] = at
        statement = (
            update(calendar_connections)
            .where(calendar_connections.c.account_id == account_id)
            .values(**values)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(statement)

    async def set_join_profile(
        self, account_id: str, twin_id: str, profile: dict[str, Any] | None
    ) -> Twin:
        statement = (
            update(twins)
            .where(
                twins.c.twin_id == twin_id,
                twins.c.account_id == account_id,
                twins.c.retired_at.is_(None),
            )
            .values(join_profile=profile)
            .returning(twins)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is None:
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)
        return _twin(row)

    async def issue_token(
        self, account_id: str, name: str, at: datetime, *, authorized_by: str | None = None
    ) -> tuple[ApiToken, str]:
        secret = fresh_secret(TOKEN_PREFIX)
        statement = (
            api_tokens.insert()
            .values(
                token_id=f"tok_{uuid.uuid4().hex[:16]}",
                account_id=account_id,
                name=_named(name, "token name"),
                token_sha256=secret_digest(secret),
                created_at=at,
            )
            .returning(api_tokens)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    await connection.execute(owner_lock(account_id))
                    if authorized_by is not None:
                        await self._require_live_credential(
                            connection, account_id, authorized_by, at
                        )
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id) from None
        return _token(row), secret

    @staticmethod
    async def _require_live_credential(
        connection: AsyncConnection, account_id: str, digest: str, at: datetime
    ) -> None:
        token = select(api_tokens.c.token_id).where(
            api_tokens.c.token_sha256 == digest,
            api_tokens.c.account_id == account_id,
            api_tokens.c.revoked_at.is_(None),
        )
        session = select(web_sessions.c.account_id).where(
            web_sessions.c.session_sha256 == digest,
            web_sessions.c.account_id == account_id,
            web_sessions.c.revoked_at.is_(None),
            web_sessions.c.expires_at > at,
        )
        live = (await connection.execute(token)).first() is not None or (
            await connection.execute(session)
        ).first() is not None
        if not live:
            raise FakeYouError(ErrorCode.API_UNAUTHORIZED)

    async def tokens(self, account_id: str) -> list[ApiToken]:
        statement = (
            select(api_tokens)
            .where(api_tokens.c.account_id == account_id)
            .order_by(api_tokens.c.created_at, api_tokens.c.token_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_token(row) for row in rows]

    async def revoke_token(self, account_id: str, token_id: str, at: datetime) -> ApiToken:
        statement = (
            update(api_tokens)
            .where(
                api_tokens.c.token_id == token_id,
                api_tokens.c.account_id == account_id,
                api_tokens.c.revoked_at.is_(None),
            )
            .values(revoked_at=at)
            .returning(api_tokens)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is None:
            raise FakeYouError(ErrorCode.API_TOKEN_UNKNOWN, token_id=token_id)
        return _token(row)

    async def token_account(self, secret: str, at: datetime) -> Account | None:
        touch = (
            update(api_tokens)
            .where(
                api_tokens.c.token_sha256 == secret_digest(secret),
                api_tokens.c.revoked_at.is_(None),
            )
            .values(last_used_at=at)
            .returning(api_tokens.c.account_id)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                account_id = (await connection.execute(touch)).scalar_one_or_none()
        return await self.account(account_id) if account_id is not None else None

    async def open_session(self, account_id: str, at: datetime, lifetime: timedelta) -> str:
        secret = fresh_secret(SESSION_PREFIX)
        statement = web_sessions.insert().values(
            session_sha256=secret_digest(secret),
            account_id=account_id,
            created_at=at,
            expires_at=at + lifetime,
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    await connection.execute(owner_lock(account_id))
                    await connection.execute(statement)
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id) from None
        return secret

    async def session_account(self, secret: str, at: datetime) -> Account | None:
        statement = select(web_sessions.c.account_id).where(
            web_sessions.c.session_sha256 == secret_digest(secret),
            web_sessions.c.revoked_at.is_(None),
            web_sessions.c.expires_at > at,
        )
        with _reachable():
            async with self._engine.connect() as connection:
                account_id = (await connection.execute(statement)).scalar_one_or_none()
        return await self.account(account_id) if account_id is not None else None

    async def store_oauth_state(
        self, state: str, data: dict[str, Any], invite: str | None, at: datetime
    ) -> None:
        statement = insert(oauth_states).values(
            state=state, data=data, invite=invite, created_at=at
        )
        statement = statement.on_conflict_do_update(
            index_elements=["state"],
            set_={
                "data": statement.excluded.data,
                "invite": statement.excluded.invite,
                "created_at": statement.excluded.created_at,
            },
        )
        purge = delete(oauth_states).where(oauth_states.c.created_at < at - timedelta(days=1))
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    await connection.execute(purge)
                    await connection.execute(statement)
        except SQLAlchemyError as error:
            raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE) from error

    async def pop_oauth_state(
        self, state: str, at: datetime, max_age: timedelta
    ) -> OAuthStateRecord | None:
        delete_statement = (
            delete(oauth_states)
            .where(oauth_states.c.state == state)
            .returning(oauth_states.c.data, oauth_states.c.invite, oauth_states.c.created_at)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(delete_statement)).mappings().first()
        except SQLAlchemyError as error:
            raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE) from error
        if row is None:
            return None
        created_at = row["created_at"]
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        if at - created_at > max_age:
            return None
        return OAuthStateRecord(
            state=state, data=row["data"], invite=row["invite"], created_at=created_at
        )

    async def revoke_session(self, secret: str, at: datetime) -> None:
        statement = (
            update(web_sessions)
            .where(
                web_sessions.c.session_sha256 == secret_digest(secret),
                web_sessions.c.revoked_at.is_(None),
            )
            .values(revoked_at=at)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(statement)

    async def invite_account(
        self, account: NewAccount, at: datetime, lifetime: timedelta
    ) -> tuple[Account, str]:
        secret = fresh_secret(INVITE_PREFIX)
        statement = (
            accounts.insert()
            .values(
                account_id=account.account_id,
                email=account.email,
                display_name=account.display_name,
                is_admin=account.is_admin,
                created_at=at,
                invite_sha256=secret_digest(secret),
                invite_expires_at=at + lifetime,
            )
            .returning(accounts)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_EXISTS) from None
        return _account(row), secret

    async def invited_account(self, secret: str, at: datetime) -> Account | None:
        statement = select(accounts).where(
            accounts.c.invite_sha256 == secret_digest(secret),
            accounts.c.invite_expires_at > at,
            accounts.c.google_subject.is_(None),
        )
        with _reachable():
            async with self._engine.connect() as connection:
                row = (await connection.execute(statement)).mappings().first()
        return _account(row) if row is not None else None

    async def revoke_credentials(self, account_id: str, at: datetime) -> None:
        tokens = (
            update(api_tokens)
            .where(api_tokens.c.account_id == account_id, api_tokens.c.revoked_at.is_(None))
            .values(revoked_at=at)
        )
        sessions = (
            update(web_sessions)
            .where(web_sessions.c.account_id == account_id, web_sessions.c.revoked_at.is_(None))
            .values(revoked_at=at)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(owner_lock(account_id))
                await connection.execute(tokens)
                await connection.execute(sessions)
                await connection.execute(
                    delete(calendar_connections).where(
                        calendar_connections.c.account_id == account_id
                    )
                )

    async def spend_allowance(
        self, account_id: str, kind: UsageKind, day: date, limit: int
    ) -> bool:
        statement = (
            insert(account_usage)
            .values(account_id=account_id, day=day, kind=kind, count=1)
            .on_conflict_do_update(
                index_elements=["account_id", "day", "kind"],
                set_={"count": account_usage.c.count + 1},
                where=account_usage.c.count < limit,
            )
            .returning(account_usage.c.count)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                spent = (await connection.execute(statement)).scalar_one_or_none()
        return spent is not None and spent <= limit

    async def usage_on(self, account_id: str, day: date) -> dict[UsageKind, int]:
        statement = select(account_usage.c.kind, account_usage.c.count).where(
            account_usage.c.account_id == account_id, account_usage.c.day == day
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        known = get_args(UsageKind)
        return {cast(UsageKind, row["kind"]): row["count"] for row in rows if row["kind"] in known}

    async def connect_calendar(
        self, account_id: str, refresh_token: bytes, scopes: str, at: datetime
    ) -> CalendarConnection:
        statement = (
            insert(calendar_connections)
            .values(
                account_id=account_id,
                refresh_token=refresh_token,
                scopes=scopes,
                connected_at=at,
                twin_id=(
                    select(twins.c.twin_id)
                    .where(twins.c.account_id == account_id, twins.c.retired_at.is_(None))
                    .order_by(twins.c.created_at, twins.c.twin_id)
                    .limit(1)
                    .scalar_subquery()
                ),
            )
            .on_conflict_do_update(
                index_elements=["account_id"],
                set_={
                    "refresh_token": refresh_token,
                    "scopes": scopes,
                    "connected_at": at,
                    "last_error": None,
                },
            )
            .returning(calendar_connections)
        )
        try:
            with _reachable():
                async with self._engine.begin() as connection:
                    await connection.execute(owner_lock(account_id))
                    row = (await connection.execute(statement)).mappings().one()
        except IntegrityError:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id) from None
        return _calendar(row)

    async def calendar(self, account_id: str) -> CalendarConnection | None:
        statement = select(calendar_connections).where(
            calendar_connections.c.account_id == account_id
        )
        with _reachable():
            async with self._engine.connect() as connection:
                row = (await connection.execute(statement)).mappings().first()
        return _calendar(row) if row is not None else None

    async def set_calendar(
        self, account_id: str, *, auto_join: bool, twin_id: str | None
    ) -> CalendarConnection:
        statement = (
            update(calendar_connections)
            .where(calendar_connections.c.account_id == account_id)
            .values(auto_join=auto_join, twin_id=twin_id)
            .returning(calendar_connections)
        )
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is None:
            raise FakeYouError(ErrorCode.CALENDAR_NOT_CONNECTED)
        return _calendar(row)

    async def forget_calendar(self, account_id: str) -> None:
        statement = delete(calendar_connections).where(
            calendar_connections.c.account_id == account_id
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(owner_lock(account_id))
                await connection.execute(statement)


def create_account_store(settings: Settings) -> AccountStore:
    database = settings.database
    url = require_url(configured_url(settings))
    return AccountStore(
        create_async_engine_for_url(
            url,
            connect_timeout_seconds=database.connect_timeout_seconds,
            statement_timeout_seconds=database.statement_timeout_seconds,
        )
    )
