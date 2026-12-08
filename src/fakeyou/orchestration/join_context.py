import asyncio
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from pydantic import ValidationError

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.conversation.session import SessionConfig
from fakeyou.foundation.participation import TwinIdentity
from fakeyou.memory.persona import (
    PersonaProfile,
    load_operator_persona,
    meeting_tool_names,
    owner_names,
    persona_digest,
)
from fakeyou.observability.report import describe_session
from fakeyou.orchestration.join_types import JoinRequest
from fakeyou.persistence.brief import (
    MeetingBrief,
    MeetingContext,
    brief_digest,
    context_path,
    load_meeting_brief,
    read_meeting_context,
    write_meeting_context,
)
from fakeyou.persistence.layout import MeetingDir, meeting_profile_dir
from fakeyou.persistence.owner_model import FrozenOwnerModel, owner_model_digest


@dataclass(frozen=True, slots=True)
class PreparedJoin:
    request: JoinRequest
    config: SessionConfig
    record_path: Path
    profile: PersonaProfile | None
    brief: MeetingBrief | None
    meeting_context: MeetingContext | None
    identity: TwinIdentity
    owner_model: FrozenOwnerModel | None = None


async def prepare_join(request: JoinRequest) -> PreparedJoin:
    request = await _with_persona_identity(request)
    config = build_session_config(request)
    profile, brief, meeting_context, config = await _load_join_context(request, config)
    config, record_path = prepare_session_paths(config, request.settings)
    return PreparedJoin(
        request=request,
        config=config,
        record_path=record_path,
        profile=profile,
        brief=brief,
        meeting_context=meeting_context,
        identity=_twin_identity(config, profile, request),
        owner_model=request.owner_model,
    )


def _twin_identity(
    config: SessionConfig, profile: PersonaProfile | None, request: JoinRequest
) -> TwinIdentity:
    return TwinIdentity(
        roster_name=config.twin_name,
        display_name=profile.display_name if profile is not None else None,
        owner_names=owner_names(profile),
        wake_phrases=tuple(
            phrase.strip() for phrase in (request.wake_phrase or "").split(",") if phrase.strip()
        ),
        default_name=request.settings.identity.twin_name,
    )


async def _with_persona_identity(request: JoinRequest) -> JoinRequest:
    identity = request.identity
    if identity.persona_path is None or None not in (identity.owner_id, identity.twin_id):
        return request
    profile = await load_operator_persona(identity)
    return replace(
        request, identity=replace(identity, owner_id=profile.owner_id, twin_id=profile.twin_id)
    )


def build_session_config(request: JoinRequest) -> SessionConfig:
    settings = request.settings
    meeting_id = parse_session_id(
        request.meeting_id if request.meeting_id is not None else uuid.uuid4().hex[:12],
        field="--meeting-id",
    )
    if request.identity.owner_id is None or request.identity.twin_id is None:
        raise FakeYouError(ErrorCode.MEETING_IDENTITY_REQUIRED)
    owner_id = parse_session_id(request.identity.owner_id, field="--owner-id")
    twin_id = parse_session_id(request.identity.twin_id, field="--twin-id")
    resolved_headless = settings.browser.headless if request.headless is None else request.headless
    meeting_overrides: dict[str, float] = {}
    if request.lobby_timeout is not None:
        meeting_overrides["lobby_timeout_seconds"] = request.lobby_timeout
    if request.duration is not None:
        meeting_overrides["session_duration_seconds"] = request.duration
    return SessionConfig(
        owner_id=owner_id,
        twin_id=twin_id,
        meeting_id=meeting_id,
        link=request.link,
        twin_name=request.twin_name or settings.identity.twin_name,
        browser_profile_dir=Path(request.profile_dir)
        if request.profile_dir
        else meeting_profile_dir(
            settings.paths.browser_profile_dir, twin_id=twin_id, meeting_id=meeting_id
        ),
        meeting=settings.meeting.model_copy(update=meeting_overrides),
        audio_health=settings.audio_health,
        attention=settings.perception.attention,
        preflight=settings.preflight,
        audio=settings.audio,
        browser=settings.browser.model_copy(update={"headless": resolved_headless}),
        conversation=settings.conversation,
        participant_policy_enabled=request.participant_policy_enabled,
        participant_evidence_enabled=request.participant_evidence_enabled,
        resume=request.resume,
    )


async def _load_join_context(
    request: JoinRequest, config: SessionConfig
) -> tuple[PersonaProfile | None, MeetingBrief | None, MeetingContext | None, SessionConfig]:
    profile: PersonaProfile | None = None
    brief: MeetingBrief | None = None
    meeting_context: MeetingContext | None = None
    if request.identity.persona_path is not None:
        profile = await load_operator_persona(request.identity)
        if profile.language != request.settings.speech.language:
            raise FakeYouError(ErrorCode.MEETING_PERSONA_LANGUAGE_MISMATCH)
        if request.memory and not (profile.allowed_tools or profile.ingest_transcripts):
            raise FakeYouError(ErrorCode.MEETING_MEMORY_REQUIRES_RECALL_OR_INGEST)
        if request.brief_path is not None:
            brief = await _load_brief(request.brief_path, config)
            meeting_tool_names(profile, brief, memory_requested=request.memory)
            config = replace(
                config,
                meet_actions_enabled=bool(
                    brief.permissions & {"meet_act", "meet_chat", "meet_leave"}
                ),
            )
            meeting_context = _meeting_context(brief, profile, request)
        elif not request.conversation_enabled:
            meeting_context = _meeting_context(
                MeetingBrief(
                    schema_version="meeting_brief/v2",
                    owner_id=config.owner_id,
                    twin_id=config.twin_id,
                    meeting_id=config.meeting_id,
                ),
                profile,
                request,
            )
        if not request.twin_name:
            config = replace(config, twin_name=profile.display_name)
    return profile, brief, meeting_context, config


def _meeting_context(
    brief: MeetingBrief, profile: PersonaProfile, request: JoinRequest
) -> MeetingContext:
    owner_model = request.owner_model
    return MeetingContext(
        schema_version="meeting_context/v1",
        brief=brief,
        brief_sha256=brief_digest(brief),
        persona_sha256=persona_digest(profile),
        owner_model_version=owner_model.version if owner_model is not None else None,
        owner_model_sha256=owner_model_digest(owner_model) if owner_model is not None else None,
    )


async def _load_brief(path: Path, config: SessionConfig) -> MeetingBrief:
    try:
        return await asyncio.to_thread(
            load_meeting_brief,
            path,
            owner_id=config.owner_id,
            twin_id=config.twin_id,
            meeting_id=config.meeting_id,
        )
    except OSError as error:
        raise FakeYouError(ErrorCode.MEETING_BRIEF_UNREADABLE, reason=error.strerror) from None
    except ValidationError as error:
        kinds = sorted(
            {item["type"] for item in error.errors(include_url=False, include_input=False)}
        )
        raise FakeYouError(
            ErrorCode.MEETING_BRIEF_SCHEMA_INVALID,
            count=error.error_count(),
            kinds=", ".join(kinds),
        ) from None


def prepare_session_paths(config: SessionConfig, settings: Settings) -> tuple[SessionConfig, Path]:
    layout = MeetingDir(settings.paths.record_dir, config.meeting_id)
    record_path = layout.record
    config = replace(
        config,
        participant_evidence_path=layout.participants,
        perception_enabled=settings.perception.enabled,
    )
    return config, record_path


async def guard_join(prepared: PreparedJoin) -> tuple[bool, bool]:
    request = prepared.request
    session_state = describe_session(request.settings.paths.journal_dir, prepared.config.meeting_id)
    if session_state == "unfinished" and not request.resume:
        raise FakeYouError(
            ErrorCode.MEETING_UNFINISHED_SESSION, meeting_id=prepared.config.meeting_id
        )
    if session_state == "finished" and request.resume:
        raise FakeYouError(ErrorCode.MEETING_ALREADY_ENDED, meeting_id=prepared.config.meeting_id)
    resuming = request.resume and session_state == "unfinished"
    context_reused = await _settle_meeting_context(
        prepared.record_path, prepared.config, prepared.meeting_context
    )
    return resuming, context_reused


async def _settle_meeting_context(
    record_path: Path, config: SessionConfig, context: MeetingContext | None
) -> bool:
    path = context_path(record_path)
    try:
        existing = read_meeting_context(path)
    except (OSError, ValueError):
        raise FakeYouError(ErrorCode.MEETING_CONTEXT_UNREADABLE, path=path) from None
    if context is None:
        if existing is not None:
            raise FakeYouError(ErrorCode.MEETING_STARTED_WITH_BRIEF, meeting_id=config.meeting_id)
        return False
    if existing is not None:
        if existing != context:
            raise FakeYouError(ErrorCode.MEETING_CONTEXT_DIFFERS)
        return True
    if await asyncio.to_thread(_has_entries, record_path):
        raise FakeYouError(
            ErrorCode.MEETING_HAS_CONVERSATION_WITHOUT_CONTEXT, meeting_id=config.meeting_id
        )
    try:
        write_meeting_context(path, context)
    except (OSError, ValueError) as error:
        raise FakeYouError(
            ErrorCode.MEETING_CONTEXT_NOT_WRITTEN, reason=type(error).__name__
        ) from None
    return False


def _has_entries(path: Path) -> bool:
    return path.exists() and path.stat().st_size > 0
