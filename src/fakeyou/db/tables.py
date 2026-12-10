from __future__ import annotations

from collections.abc import MutableMapping
from typing import Literal

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    PrimaryKeyConstraint,
    Select,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    false,
    func,
    select,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

voiceprints = Table(
    "voiceprints",
    metadata,
    Column("person_id", Text, primary_key=True),
    Column("embedding", LargeBinary, nullable=False),
    Column("dim", SmallInteger, nullable=False),
    Column("n_utterances", Integer, nullable=False),
    Column("consent_ts", DateTime(timezone=True), nullable=False),
    Column("policy_version", Text, nullable=False),
    Column("is_negative", Boolean, nullable=False, server_default=false()),
    Column("enrolled_at", DateTime(timezone=True), nullable=False),
    Column("last_used_at", DateTime(timezone=True), nullable=False),
    Column("owner_name", Text, nullable=False),
)

meeting_sessions = Table(
    "meeting_sessions",
    metadata,
    Column("meeting_id", Text, primary_key=True),
    Column("owner_id", Text, nullable=False, index=True),
    Column("desired_state", Text, nullable=False),
    Column("phase", Text, nullable=False),
    Column("terminal_reason", Text, nullable=True),
    Column("detail", Text, nullable=True),
    Column("attempt_id", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("lease_owner", Text, nullable=True),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("payload", JSONB(none_as_null=True), nullable=True),
    Column("join_requested_at", DateTime(timezone=True), nullable=True),
    Column("admitted_at", DateTime(timezone=True), nullable=True),
    Column("scheduled_at", DateTime(timezone=True), nullable=True),
    Column("live_seconds_cap", Float, nullable=True),
)


owner_model_revisions = Table(
    "owner_model_revisions",
    metadata,
    Column("revision_id", Text, primary_key=True),
    Column("item_id", Text, nullable=False),
    Column("revision", Integer, nullable=False),
    Column("owner_id", Text, nullable=False),
    Column("twin_id", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("topic", Text, nullable=False),
    Column("statement", Text, nullable=False),
    Column("reason", Text, nullable=True),
    Column("confidence", Text, nullable=False),
    Column("disclosure", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("model_version", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=True),
    Column("valid_at", DateTime(timezone=True), nullable=True),
    Column("meeting_id", Text, nullable=True),
    Column("evidence", JSONB(none_as_null=True), nullable=True),
    UniqueConstraint("item_id", "revision", name="owner_model_item_revision"),
    UniqueConstraint("owner_id", "twin_id", "model_version", name="owner_model_version"),
    Index("owner_model_scope", "owner_id", "twin_id"),
)


accounts = Table(
    "accounts",
    metadata,
    Column("account_id", Text, primary_key=True),
    Column("google_subject", Text, nullable=True, unique=True),
    Column("email", Text, nullable=False, unique=True),
    Column("display_name", Text, nullable=False),
    Column("is_admin", Boolean, nullable=False, server_default=false()),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
    Column("invite_sha256", Text, nullable=True),
    Column("invite_expires_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("invite_sha256", name="uq_accounts_invite_sha256"),
)


account_usage = Table(
    "account_usage",
    metadata,
    Column("account_id", Text, ForeignKey("accounts.account_id"), nullable=False),
    Column("day", Date, nullable=False),
    Column("kind", Text, nullable=False),
    Column("count", Integer, nullable=False),
    PrimaryKeyConstraint("account_id", "day", "kind"),
)


twins = Table(
    "twins",
    metadata,
    Column("twin_id", Text, primary_key=True),
    Column("account_id", Text, ForeignKey("accounts.account_id"), nullable=False, index=True),
    Column("display_name", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("retired_at", DateTime(timezone=True), nullable=True),
    Column("join_profile", JSONB, nullable=True),
)


calendar_connections = Table(
    "calendar_connections",
    metadata,
    Column("account_id", Text, ForeignKey("accounts.account_id"), primary_key=True),
    Column("refresh_token", LargeBinary, nullable=False),
    Column("scopes", Text, nullable=False),
    Column("connected_at", DateTime(timezone=True), nullable=False),
    Column("auto_join", Boolean, nullable=False, server_default=true()),
    Column("twin_id", Text, ForeignKey("twins.twin_id"), nullable=True),
    Column("last_synced_at", DateTime(timezone=True), nullable=True),
    Column("last_attempt_at", DateTime(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
)


calendar_meetings = Table(
    "calendar_meetings",
    metadata,
    Column("account_id", Text, ForeignKey("accounts.account_id"), nullable=False),
    Column("event_id", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("meet_link", Text, nullable=False),
    Column("starts_at", DateTime(timezone=True), nullable=False, index=True),
    Column("ends_at", DateTime(timezone=True), nullable=False),
    Column("skipped", Boolean, nullable=False, server_default=false()),
    Column("attended", Boolean, nullable=False, server_default=true()),
    Column("meeting_id", Text, nullable=True),
    Column("outcome", Text, nullable=True),
    Column("settled_at", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("account_id", "event_id"),
)


api_tokens = Table(
    "api_tokens",
    metadata,
    Column("token_id", Text, primary_key=True),
    Column("account_id", Text, ForeignKey("accounts.account_id"), nullable=False, index=True),
    Column("name", Text, nullable=False),
    Column("token_sha256", Text, nullable=False, unique=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
)


web_sessions = Table(
    "web_sessions",
    metadata,
    Column("session_sha256", Text, primary_key=True),
    Column("account_id", Text, ForeignKey("accounts.account_id"), nullable=False, index=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
)


oauth_states = Table(
    "oauth_states",
    metadata,
    Column("state", Text, primary_key=True),
    Column("data", JSONB, nullable=False),
    Column("invite", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


def include_name(
    name: str | None,
    type_: Literal[
        "schema",
        "table",
        "column",
        "index",
        "unique_constraint",
        "foreign_key_constraint",
        "check_constraint",
    ],
    _parent_names: MutableMapping[
        Literal["schema_name", "table_name", "schema_qualified_table_name"], str | None
    ],
) -> bool:
    if type_ == "table":
        return name is not None and name in metadata.tables
    return True


def owner_lock(owner_id: str) -> Select[tuple[None]]:
    return select(func.pg_advisory_xact_lock(func.hashtext(owner_id)))
