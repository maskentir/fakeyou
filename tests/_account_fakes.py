import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.accounts import (
    INVITE_PREFIX,
    SESSION_PREFIX,
    TOKEN_PREFIX,
    Account,
    ApiToken,
    CalendarConnection,
    NewAccount,
    OAuthStateRecord,
    Twin,
    UsageKind,
    fresh_secret,
    secret_digest,
)
from tests._session_status_fakes import (
    MemorySessionStatus,
)


class MemoryAccounts:
    def __init__(self) -> None:
        self._accounts: dict[str, Account] = {}
        self._twins: dict[str, Twin] = {}
        self._tokens: dict[str, tuple[ApiToken, str]] = {}
        self._sessions: dict[str, tuple[str, datetime, datetime | None]] = {}
        self._invites: dict[str, tuple[str, datetime]] = {}
        self._oauth_states: dict[str, OAuthStateRecord] = {}
        self.usage: dict[tuple[str, date, str], int] = {}
        self.calendars: dict[str, CalendarConnection] = {}
        self.sessions: MemorySessionStatus | None = None

    def seed(self, account: NewAccount, at: datetime) -> Account:
        created = Account(
            account_id=account.account_id,
            email=account.email,
            display_name=account.display_name,
            is_admin=account.is_admin,
            google_subject=None,
            created_at=at,
            last_login_at=None,
        )
        self._accounts[account.account_id] = created
        return created

    def seed_twin(self, account_id: str, twin_id: str, at: datetime) -> Twin:
        twin = Twin(twin_id, account_id, twin_id, at, None)
        self._twins[twin_id] = twin
        return twin

    async def create_account(self, account: NewAccount, at: datetime) -> Account:
        email = account.email.casefold()
        if account.account_id in self._accounts or any(
            existing.email == email for existing in self._accounts.values()
        ):
            raise FakeYouError(ErrorCode.ACCOUNT_EXISTS)
        created = Account(
            account_id=account.account_id,
            email=email,
            display_name=account.display_name,
            is_admin=account.is_admin,
            google_subject=None,
            created_at=at,
            last_login_at=None,
        )
        self._accounts[account.account_id] = created
        return created

    async def account(self, account_id: str) -> Account | None:
        return self._accounts.get(account_id)

    async def account_by_email(self, email: str) -> Account | None:
        folded = email.casefold()
        return next((item for item in self._accounts.values() if item.email == folded), None)

    async def account_by_subject(self, subject: str) -> Account | None:
        return next(
            (item for item in self._accounts.values() if item.google_subject == subject), None
        )

    def _known(self, account_id: str) -> Account:
        account = self._accounts.get(account_id)
        if account is None:
            raise FakeYouError(ErrorCode.ACCOUNT_UNKNOWN, account_id=account_id)
        return account

    async def record_sign_in(self, account_id: str, subject: str, at: datetime) -> Account:
        account = self._known(account_id)
        owner = await self.account_by_subject(subject)
        if account.google_subject not in (None, subject) or (
            owner is not None and owner.account_id != account_id
        ):
            raise FakeYouError(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)
        updated = replace(account, google_subject=subject, last_login_at=at)
        self._accounts[account_id] = updated
        self._invites = {
            digest: invite for digest, invite in self._invites.items() if invite[0] != account_id
        }
        return updated

    async def create_signed_in_account(
        self, account: NewAccount, *, subject: str, twin_id: str, at: datetime
    ) -> Account:
        if await self.account_by_subject(subject) is not None or twin_id in self._twins:
            raise FakeYouError(ErrorCode.ACCOUNT_EXISTS)
        created = await self.create_account(account, at)
        self._twins[twin_id] = Twin(twin_id, created.account_id, created.display_name, at, None)
        bound = replace(created, google_subject=subject, last_login_at=at)
        self._accounts[created.account_id] = bound
        return bound

    async def set_admin(self, account_id: str, *, is_admin: bool) -> Account:
        account = self._known(account_id)
        others = [item for item in self._accounts.values() if item.account_id != account_id]
        if account.is_admin and not is_admin and not any(item.is_admin for item in others):
            raise FakeYouError(ErrorCode.ACCOUNT_INVALID, reason="the last admin keeps the flag")
        updated = replace(account, is_admin=is_admin)
        self._accounts[account_id] = updated
        return updated

    async def accounts(self) -> list[Account]:
        return sorted(self._accounts.values(), key=lambda item: (item.created_at, item.account_id))

    async def create_twin(
        self, account_id: str, twin_id: str, display_name: str, at: datetime
    ) -> Twin:
        self._known(account_id)
        if twin_id in self._twins:
            raise FakeYouError(ErrorCode.TWIN_EXISTS, twin_id=twin_id)
        twin = Twin(twin_id, account_id, display_name, at, None)
        self._twins[twin_id] = twin
        return twin

    async def twins(self, account_id: str) -> list[Twin]:
        return sorted(
            (
                twin
                for twin in self._twins.values()
                if twin.account_id == account_id and twin.retired_at is None
            ),
            key=lambda twin: (twin.created_at, twin.twin_id),
        )

    async def twin(self, twin_id: str) -> Twin | None:
        return self._twins.get(twin_id)

    async def retire_twin(self, account_id: str, twin_id: str, at: datetime) -> Twin:
        twin = self._twins.get(twin_id)
        if twin is None or twin.account_id != account_id or twin.retired_at is not None:
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)
        retired = replace(twin, retired_at=at)
        self._twins[twin_id] = retired
        for owner, connection in list(self.calendars.items()):
            if connection.twin_id == twin_id:
                self.calendars[owner] = replace(connection, twin_id=None)
        if self.sessions is not None:
            self.sessions.stop_retired_twin(account_id, twin_id, at)
        return retired

    async def issue_token(
        self, account_id: str, name: str, at: datetime, *, authorized_by: str | None = None
    ) -> tuple[ApiToken, str]:
        if authorized_by is not None and not self._live_credential(account_id, authorized_by, at):
            raise FakeYouError(ErrorCode.API_UNAUTHORIZED)
        return self.install_token(account_id, name, fresh_secret(TOKEN_PREFIX), at)

    def _live_credential(self, account_id: str, digest: str, at: datetime) -> bool:
        token_live = any(
            stored == digest and token.account_id == account_id and token.revoked_at is None
            for token, stored in self._tokens.values()
        )
        session = self._sessions.get(digest)
        session_live = (
            session is not None
            and session[0] == account_id
            and session[2] is None
            and session[1] > at
        )
        return token_live or session_live

    def install_token(
        self, account_id: str, name: str, secret: str, at: datetime
    ) -> tuple[ApiToken, str]:
        self._known(account_id)
        token = ApiToken(f"tok_{uuid.uuid4().hex[:16]}", account_id, name, at, None, None)
        self._tokens[token.token_id] = (token, secret_digest(secret))
        return token, secret

    async def tokens(self, account_id: str) -> list[ApiToken]:
        return [token for token, _digest in self._tokens.values() if token.account_id == account_id]

    async def revoke_token(self, account_id: str, token_id: str, at: datetime) -> ApiToken:
        stored = self._tokens.get(token_id)
        if stored is None or stored[0].account_id != account_id or stored[0].revoked_at:
            raise FakeYouError(ErrorCode.API_TOKEN_UNKNOWN, token_id=token_id)
        revoked = replace(stored[0], revoked_at=at)
        self._tokens[token_id] = (revoked, stored[1])
        return revoked

    async def token_account(self, secret: str, at: datetime) -> Account | None:
        digest = secret_digest(secret)
        for token_id, (token, stored) in self._tokens.items():
            if stored == digest and token.revoked_at is None:
                self._tokens[token_id] = (replace(token, last_used_at=at), stored)
                return self._accounts.get(token.account_id)
        return None

    async def open_session(self, account_id: str, at: datetime, lifetime: timedelta) -> str:
        secret = fresh_secret(SESSION_PREFIX)
        self._sessions[secret_digest(secret)] = (account_id, at + lifetime, None)
        return secret

    async def session_account(self, secret: str, at: datetime) -> Account | None:
        session = self._sessions.get(secret_digest(secret))
        if session is None or session[2] is not None or session[1] <= at:
            return None
        return self._accounts.get(session[0])

    async def store_oauth_state(
        self, state: str, data: dict[str, Any], invite: str | None, at: datetime
    ) -> None:
        self._oauth_states = {
            key: record
            for key, record in self._oauth_states.items()
            if at - record.created_at <= timedelta(days=1)
        }
        self._oauth_states[state] = OAuthStateRecord(
            state=state, data=data, invite=invite, created_at=at
        )

    async def pop_oauth_state(
        self, state: str, at: datetime, max_age: timedelta
    ) -> OAuthStateRecord | None:
        record = self._oauth_states.pop(state, None)
        if record is None or at - record.created_at > max_age:
            return None
        return record

    async def revoke_session(self, secret: str, at: datetime) -> None:
        digest = secret_digest(secret)
        session = self._sessions.get(digest)
        if session is not None and session[2] is None:
            self._sessions[digest] = (session[0], session[1], at)

    async def invite_account(
        self, account: NewAccount, at: datetime, lifetime: timedelta
    ) -> tuple[Account, str]:
        created = await self.create_account(account, at)
        secret = fresh_secret(INVITE_PREFIX)
        self._invites[secret_digest(secret)] = (created.account_id, at + lifetime)
        return created, secret

    async def invited_account(self, secret: str, at: datetime) -> Account | None:
        invite = self._invites.get(secret_digest(secret))
        if invite is None or invite[1] <= at:
            return None
        account = self._accounts.get(invite[0])
        return account if account is not None and account.google_subject is None else None

    async def revoke_credentials(self, account_id: str, at: datetime) -> None:
        for token_id, (token, digest) in list(self._tokens.items()):
            if token.account_id == account_id and token.revoked_at is None:
                self._tokens[token_id] = (replace(token, revoked_at=at), digest)
        for digest, session in list(self._sessions.items()):
            if session[0] == account_id and session[2] is None:
                self._sessions[digest] = (session[0], session[1], at)
        self.calendars.pop(account_id, None)

    async def spend_allowance(
        self, account_id: str, kind: UsageKind, day: date, limit: int
    ) -> bool:
        key = (account_id, day, kind)
        if self.usage.get(key, 0) >= limit:
            return False
        self.usage[key] = self.usage.get(key, 0) + 1
        return True

    async def usage_on(self, account_id: str, day: date) -> dict[UsageKind, int]:
        return {
            cast(UsageKind, kind): count
            for (owner, spent_on, kind), count in self.usage.items()
            if owner == account_id and spent_on == day
        }

    async def connect_calendar(
        self, account_id: str, refresh_token: bytes, scopes: str, at: datetime
    ) -> CalendarConnection:
        self._known(account_id)
        previous = self.calendars.get(account_id)
        connection = CalendarConnection(
            account_id=account_id,
            refresh_token=refresh_token,
            scopes=scopes,
            connected_at=at,
            auto_join=previous.auto_join if previous is not None else True,
            twin_id=previous.twin_id if previous is not None else self._first_twin(account_id),
            last_synced_at=previous.last_synced_at if previous is not None else None,
            last_error=None,
        )
        self.calendars[account_id] = connection
        return connection

    def _first_twin(self, account_id: str) -> str | None:
        active = [
            twin
            for twin in self._twins.values()
            if twin.account_id == account_id and twin.retired_at is None
        ]
        return (
            min(active, key=lambda twin: (twin.created_at, twin.twin_id)).twin_id
            if active
            else None
        )

    async def calendar(self, account_id: str) -> CalendarConnection | None:
        return self.calendars.get(account_id)

    async def set_calendar(
        self, account_id: str, *, auto_join: bool, twin_id: str | None
    ) -> CalendarConnection:
        current = self.calendars.get(account_id)
        if current is None:
            raise FakeYouError(ErrorCode.CALENDAR_NOT_CONNECTED)
        updated = replace(current, auto_join=auto_join, twin_id=twin_id)
        self.calendars[account_id] = updated
        return updated

    async def forget_calendar(self, account_id: str) -> None:
        self.calendars.pop(account_id, None)

    async def set_join_profile(
        self, account_id: str, twin_id: str, profile: dict[str, Any] | None
    ) -> Twin:
        twin = self._twins.get(twin_id)
        if twin is None or twin.account_id != account_id or twin.retired_at is not None:
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)
        updated = replace(twin, join_profile=profile)
        self._twins[twin_id] = updated
        return updated

    async def auto_join_calendars(self) -> list[CalendarConnection]:
        return [
            connection
            for _account_id, connection in sorted(self.calendars.items())
            if connection.auto_join
        ]

    async def record_calendar_sync(self, account_id: str, at: datetime, error: str | None) -> None:
        current = self.calendars.get(account_id)
        if current is None:
            return
        synced = at if error is None else current.last_synced_at
        self.calendars[account_id] = replace(
            current, last_synced_at=synced, last_error=error, last_attempt_at=at
        )

    async def create_twin_within(
        self, account_id: str, twin_id: str, display_name: str, at: datetime, *, limit: int
    ) -> Twin:
        if len(await self.twins(account_id)) >= limit:
            raise FakeYouError(ErrorCode.ACCOUNT_LIMIT_REACHED, limit=f"{limit} twins per account")
        return await self.create_twin(account_id, twin_id, display_name, at)


SEEDED_AT = datetime(2026, 10, 1, tzinfo=UTC)


def accounts_for(
    owner_id: str, twin_ids: tuple[str, ...], token: str, *, is_admin: bool = False
) -> MemoryAccounts:
    accounts = MemoryAccounts()
    accounts.seed(NewAccount(owner_id, f"{owner_id}@example.com", owner_id, is_admin), SEEDED_AT)
    for twin_id in twin_ids:
        accounts.seed_twin(owner_id, twin_id, SEEDED_AT)
    accounts.install_token(owner_id, "tests", token, SEEDED_AT)
    return accounts
