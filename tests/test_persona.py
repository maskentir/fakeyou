import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.catalog.exit_codes import ExitCode
from fakeyou.config.identifiers import SessionId, is_identifier
from fakeyou.memory.persona import (
    OperatorIdentity,
    PersonaProfile,
    load_operator_persona,
    load_persona,
    memory_group_for,
    persona_digest,
    require_persona_group,
)
from fakeyou.orchestration.persona_prompt import build_persona_prompt
from tests._persona_support import EXAMPLES, profile, profile_data

EXAMPLE_PROFILE = EXAMPLES / "persona.example.json"


EXAMPLE_PERSONA_DIGEST = "5c18c94ba7c61e94927080c409b706a9bb57e8de398e4fdb2a39c85355286b14"


def identity(owner_id: str = "owner-a", twin_id: str = "twin-a") -> dict[str, str]:
    return {"owner_id": owner_id, "twin_id": twin_id}


def write_profile(tmp_path: Path, content: str) -> Path:
    path = tmp_path / "persona.json"
    path.write_text(content, encoding="utf-8")
    return path


async def test_example_profile_is_valid_and_synthetic() -> None:
    example = json.loads(EXAMPLE_PROFILE.read_text(encoding="utf-8"))

    loaded = await load_persona(
        EXAMPLE_PROFILE, **identity(owner_id=example["owner_id"], twin_id=example["twin_id"])
    )

    assert loaded.allowed_tools == frozenset({"recall_meeting_context"})
    assert loaded.ingest_transcripts is True


async def test_load_persona_returns_validated_profile(tmp_path: Path) -> None:
    path = write_profile(tmp_path, json.dumps(profile_data()))

    loaded = await load_persona(path, **identity())

    assert loaded == profile()


@pytest.mark.parametrize(
    ("moved", "named"),
    [
        ({"verified_facts": ["The beta launches in October"]}, "verified_facts"),
        ({"goals": []}, "goals"),
        ({"verified_facts": [], "goals": []}, "verified_facts, goals"),
    ],
)
async def test_load_persona_points_owner_knowledge_to_the_owner_model_import(
    tmp_path: Path, moved: dict[str, object], named: str
) -> None:
    path = write_profile(tmp_path, json.dumps({**profile_data(), **moved}))

    with pytest.raises(FakeYouError, match="now live in the owner model") as caught:
        await load_persona(path, **identity())

    assert caught.value.code is ErrorCode.PERSONA_KNOWLEDGE_MOVED
    assert caught.value.exit_code is ExitCode.INPUT_REJECTED
    assert f"persona fields {named} now live in the owner model" in str(caught.value)
    assert "fakeyou owner-model import --persona PATH" in str(caught.value)


async def test_the_operator_persona_of_a_worker_session_refuses_owner_knowledge(
    tmp_path: Path,
) -> None:
    path = tmp_path / "worker-persona.json"
    path.write_text(json.dumps({**profile_data(), "goals": ["Keep the sync short"]}))

    with pytest.raises(FakeYouError, match="owner-model import") as caught:
        await load_operator_persona(OperatorIdentity(path, "owner-a", "twin-a"))

    assert caught.value.code is ErrorCode.PERSONA_KNOWLEDGE_MOVED


async def test_load_persona_rejects_malformed_json(tmp_path: Path) -> None:
    path = write_profile(tmp_path, '{"owner_id": "owner-a",')

    with pytest.raises(ValidationError, match="json_invalid|Invalid JSON"):
        await load_persona(path, **identity())


@pytest.mark.parametrize(
    ("owner_id", "twin_id"), [("owner-b", "twin-a"), ("owner-a", "twin-b"), ("twin-a", "owner-a")]
)
async def test_load_persona_rejects_identity_mismatch(
    tmp_path: Path, owner_id: str, twin_id: str
) -> None:
    path = write_profile(tmp_path, json.dumps(profile_data()))

    with pytest.raises(FakeYouError, match="owner_id and twin_id") as caught:
        await load_persona(path, **identity(owner_id=owner_id, twin_id=twin_id))
    assert caught.value.code is ErrorCode.PERSONA_IDENTITY_MISMATCH


@pytest.mark.parametrize(
    "overrides",
    [
        {"unexpected": "field"},
        {"role": "   "},
        {"display_name": ""},
        {"speaking_style": " "},
        {"role": "x" * 501},
        {"allowed_tools": ["remember_meeting_fact"]},
        {"allowed_tools": ["browser_click"]},
        {"language": "fr"},
        {"owner_id": "bad owner"},
        {"twin_id": "bad:twin"},
        {"owner_id": "../owner"},
        {"twin_id": "twin/../../x"},
        {"ingest_transcripts": "sometimes"},
        {"vocabulary": ["Orchid", "  "]},
        {"vocabulary": ["x" * 65]},
        {"vocabulary": [f"term{index}" for index in range(31)]},
    ],
)
def test_profile_rejects_invalid_fields(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        profile(**overrides)


def test_profile_errors_hide_input_values() -> None:
    with pytest.raises(ValidationError) as caught:
        profile(role="x" * 501, owner_id="private owner value")

    assert "private owner value" not in str(caught.value)
    assert "x" * 50 not in str(caught.value)


def test_profile_defaults_are_conservative() -> None:
    minimal = PersonaProfile.model_validate(
        {
            "owner_id": "owner-a",
            "twin_id": "twin-a",
            "display_name": "Rani Twin",
            "role": "Product lead",
        }
    )

    assert minimal.language == "id"
    assert minimal.speaking_style == "concise"
    assert minimal.allowed_tools == frozenset()
    assert minimal.ingest_transcripts is False
    assert minimal.vocabulary == ()


def test_profile_is_immutable() -> None:
    loaded = profile()

    with pytest.raises(ValidationError):
        loaded.owner_id = SessionId("owner-b")
    assert isinstance(loaded.vocabulary, tuple)
    assert isinstance(loaded.allowed_tools, frozenset)


def test_memory_group_is_stable_across_rename_and_meetings() -> None:
    original = profile()
    renamed = profile(display_name="Rani Assistant", role="Different role")

    assert renamed.memory_group == original.memory_group
    assert is_identifier(original.memory_group)
    assert original.memory_group.startswith("twin_")
    assert "owner-a" not in original.memory_group


def test_memory_group_isolates_owners_and_twins() -> None:
    groups = {
        profile(owner_id=owner_id, twin_id=twin_id).memory_group
        for owner_id, twin_id in (
            ("owner-a", "twin-a"),
            ("owner-a", "twin-b"),
            ("owner-b", "twin-a"),
            ("owner-b", "twin-b"),
            ("twin-a", "owner-a"),
            ("owner_a", "twin"),
            ("owner", "a_twin"),
        )
    }

    assert len(groups) == 7


def test_memory_group_for_is_deterministic_scoped_and_matches_profile() -> None:
    group = memory_group_for("owner-a", "twin-a")

    assert group == memory_group_for("owner-a", "twin-a")
    assert group != memory_group_for("owner-a", "twin-b")
    assert group.startswith("twin_")
    assert group == profile(owner_id="owner-a", twin_id="twin-a").memory_group


def test_every_surface_derives_the_same_persona_group() -> None:
    built = profile(owner_id="owner-1", twin_id="twin-1")

    assert built.memory_group == memory_group_for("owner-1", "twin-1")
    assert (
        require_persona_group(built.memory_group, owner_id="owner-1", twin_id="twin-1")
        == built.memory_group
    )
    with pytest.raises(FakeYouError, match="does not match the ingestion status") as caught:
        require_persona_group("local_twin", owner_id="owner-1", twin_id="twin-1")
    assert caught.value.code is ErrorCode.MEMORY_INGESTION_GROUP_MISMATCH


def test_persona_digest_of_the_example_profile_is_pinned() -> None:
    loaded = PersonaProfile.model_validate_json(EXAMPLE_PROFILE.read_bytes())

    assert loaded.model_dump(mode="json")["allowed_tools"] == ["recall_meeting_context"]
    assert persona_digest(loaded) == EXAMPLE_PERSONA_DIGEST


async def test_persona_digest_ignores_file_formatting_and_key_order(tmp_path: Path) -> None:
    data = profile_data(owner_id="demo_owner", twin_id="demo_twin")
    compact = tmp_path / "compact.json"
    spaced = tmp_path / "spaced.json"
    compact.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    spaced.write_text(json.dumps(dict(reversed(data.items())), indent=4), encoding="utf-8")

    first = await load_persona(compact, owner_id="demo_owner", twin_id="demo_twin")
    second = await load_persona(spaced, owner_id="demo_owner", twin_id="demo_twin")

    assert persona_digest(first) == persona_digest(second)


@pytest.mark.parametrize(
    "overrides",
    [
        {"speaking_style": "Long and formal"},
        {"allowed_tools": []},
        {"vocabulary": ["Orchid"]},
    ],
)
def test_persona_digest_changes_with_profile_content(overrides: dict[str, object]) -> None:
    assert persona_digest(profile(**overrides)) != persona_digest(profile())


def test_persona_digest_keeps_list_order() -> None:
    forward = profile(vocabulary=["Orchid", "Rani"])
    backward = profile(vocabulary=["Rani", "Orchid"])

    assert persona_digest(forward) != persona_digest(backward)
    assert persona_digest(forward) == persona_digest(profile(vocabulary=["Orchid", "Rani"]))


def test_the_twin_never_claims_to_be_human_whatever_the_disclosure_setting() -> None:
    for disclosure in ("when_asked", "upfront"):
        loaded = PersonaProfile.model_validate(
            {
                **profile_data(owner_id="demo_owner", twin_id="demo_twin"),
                "ai_disclosure": disclosure,
            }
        )

        prompt = build_persona_prompt(loaded, language=loaded.language)

        assert "never claim or imply that you are human" in prompt


def test_upfront_disclosure_asks_the_twin_to_say_it_first() -> None:
    data = profile_data(owner_id="demo_owner", twin_id="demo_twin")
    upfront = PersonaProfile.model_validate({**data, "ai_disclosure": "upfront"})
    when_asked = PersonaProfile.model_validate(data)

    upfront_prompt = build_persona_prompt(upfront, language="en")
    when_asked_prompt = build_persona_prompt(when_asked, language="en")

    assert "The first time you speak" in upfront_prompt
    assert "overrides the general rule not to bring it up" in upfront_prompt
    assert "The first time you speak" not in when_asked_prompt
    assert "otherwise never bring it up" in when_asked_prompt
    assert when_asked.ai_disclosure == "when_asked"


def test_there_is_no_setting_that_lets_the_twin_deny_being_an_ai() -> None:
    with pytest.raises(ValidationError):
        PersonaProfile.model_validate(
            {**profile_data(owner_id="demo_owner", twin_id="demo_twin"), "ai_disclosure": "never"}
        )
