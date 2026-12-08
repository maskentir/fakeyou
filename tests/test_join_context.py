from dataclasses import replace
from pathlib import Path

from fakeyou.config.settings import Settings
from fakeyou.memory.persona import OperatorIdentity
from fakeyou.orchestration.join_context import prepare_join
from fakeyou.orchestration.join_types import JoinRequest
from fakeyou.persistence.owner_model import (
    FrozenOwnerModel,
    FrozenOwnerModelItem,
    owner_model_digest,
)
from tests._cli_support import MEET_LINK, write_brief, write_persona

OWNER_MODEL = FrozenOwnerModel(
    version=7,
    items=(
        FrozenOwnerModelItem(
            item_id="ship",
            kind="position",
            topic="release",
            statement="Ship after the load test passes.",
            confidence="firm",
            disclosure="room_speakable",
        ),
    ),
)


def _request(settings: Settings, tmp_path: Path) -> JoinRequest:
    return JoinRequest(
        link=MEET_LINK,
        settings=settings,
        identity=OperatorIdentity(write_persona(tmp_path)),
        audio_enabled=True,
        meeting_id="meeting-9",
        conversation_enabled=True,
        brief_path=write_brief(tmp_path),
    )


async def test_the_frozen_owner_model_reaches_the_join_and_its_context(
    settings: Settings, tmp_path: Path
) -> None:
    prepared = await prepare_join(replace(_request(settings, tmp_path), owner_model=OWNER_MODEL))

    assert prepared.owner_model == OWNER_MODEL
    assert prepared.meeting_context is not None
    assert prepared.meeting_context.owner_model_version == 7
    assert prepared.meeting_context.owner_model_sha256 == owner_model_digest(OWNER_MODEL)


async def test_a_local_join_without_an_owner_model_records_none(
    settings: Settings, tmp_path: Path
) -> None:
    prepared = await prepare_join(_request(settings, tmp_path))

    assert prepared.owner_model is None
    assert prepared.meeting_context is not None
    assert prepared.meeting_context.owner_model_version is None
    assert prepared.meeting_context.owner_model_sha256 is None


async def test_a_silent_notetaker_with_a_persona_records_an_ownership_context(
    settings: Settings, tmp_path: Path
) -> None:
    request = replace(_request(settings, tmp_path), conversation_enabled=False, brief_path=None)

    prepared = await prepare_join(request)

    context = prepared.meeting_context
    assert prepared.profile is not None
    assert context is not None
    assert (context.brief.owner_id, context.brief.twin_id, context.brief.meeting_id) == (
        prepared.config.owner_id,
        prepared.config.twin_id,
        "meeting-9",
    )
    assert (context.brief.objectives, context.brief.questions, context.brief.agenda) == ((), (), ())


async def test_a_conversation_without_a_brief_gets_no_invented_brief(
    settings: Settings, tmp_path: Path
) -> None:
    prepared = await prepare_join(replace(_request(settings, tmp_path), brief_path=None))

    assert prepared.meeting_context is None


async def test_the_identity_unites_roster_display_and_default_names(
    settings: Settings, tmp_path: Path
) -> None:
    request = replace(
        _request(settings, tmp_path), twin_name="Fakeyou Twin DI-3", wake_phrase="hey twin, yo"
    )

    prepared = await prepare_join(request)

    identity = prepared.identity
    assert identity.roster_name == "Fakeyou Twin DI-3"
    assert identity.display_name == "Rani Twin"
    assert identity.wake_phrases == ("hey twin", "yo")
    assert identity.twin_names == (
        "hey twin",
        "yo",
        "Fakeyou Twin DI-3",
        "Rani Twin",
        "Settings Twin",
    )
    assert identity.diverges


async def test_the_roster_defaults_to_the_display_name(settings: Settings, tmp_path: Path) -> None:
    prepared = await prepare_join(_request(settings, tmp_path))

    assert prepared.config.twin_name == "Rani Twin"
    assert prepared.identity.roster_name == "Rani Twin"
    assert prepared.identity.twin_names == ("Rani Twin", "Settings Twin")
    assert not prepared.identity.diverges
