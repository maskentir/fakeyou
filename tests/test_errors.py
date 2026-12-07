import re
import string
from pathlib import Path
from typing import override

import pytest

from fakeyou.api.errors import http_status_for
from fakeyou.catalog.errors import CATALOG, ErrorCode, FakeYouError
from fakeyou.catalog.exit_codes import ExitCode
from fakeyou.persistence.ingestion_status import RecordLockError, record_lock


class Placeholder:
    @override
    def __format__(self, format_spec: str) -> str:
        return "value"

    @override
    def __repr__(self) -> str:
        return "value"


def _field_names(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name is not None}


def _error(code: ErrorCode) -> FakeYouError:
    fields = {name: Placeholder() for name in _field_names(CATALOG[code].template)}
    return FakeYouError(code, **fields)


def test_catalog_has_exactly_one_entry_per_code() -> None:
    assert set(CATALOG) == set(ErrorCode)


def test_code_values_are_dotted_and_unique() -> None:
    values = [code.value for code in ErrorCode]

    assert len(set(values)) == len(values)
    assert all(re.fullmatch(r"[a-z_]+\.[a-z_]+", value) for value in values)


def test_code_member_names_follow_their_values() -> None:
    assert all(code.name == code.value.replace(".", "_").upper() for code in ErrorCode)


@pytest.mark.parametrize("code", list(ErrorCode), ids=lambda code: code.value)
def test_templates_name_only_plain_fields(code: ErrorCode) -> None:
    names = {
        name
        for _, name, _, _ in string.Formatter().parse(CATALOG[code].template)
        if name is not None
    }

    assert "" not in names
    assert all(name.isidentifier() for name in names)


@pytest.mark.parametrize("code", list(ErrorCode), ids=lambda code: code.value)
def test_every_template_renders_without_leftover_braces(code: ErrorCode) -> None:
    message = str(_error(code))

    assert message
    assert "{" not in message
    assert "}" not in message


@pytest.mark.parametrize("code", list(ErrorCode), ids=lambda code: code.value)
def test_error_carries_the_exit_code_of_its_spec(code: ErrorCode) -> None:
    error = _error(code)

    assert error.code is code
    assert error.exit_code is CATALOG[code].exit_code
    assert isinstance(error.exit_code, ExitCode)


def test_missing_database_url_names_the_setting() -> None:
    assert str(FakeYouError(ErrorCode.DATABASE_URL_MISSING)) == (
        "Set FAKEYOU_DATABASE__URL in .env before using this command."
    )


def test_schema_outdated_points_at_the_upgrade_command() -> None:
    error = FakeYouError(ErrorCode.DATABASE_SCHEMA_OUTDATED, found="0000", expected="0001")

    assert str(error) == "database schema is at 0000, expected 0001; run `fakeyou db upgrade`"


def test_format_specs_are_applied_by_the_catalog() -> None:
    error = FakeYouError(
        ErrorCode.VOICEPRINT_CLIP_TOO_SHORT, label="a.wav", seconds=0.5, minimum=3.0
    )

    assert str(error) == "clip too short: a.wav holds 0.50s of audio, need at least 3.0s"


def test_conversion_flag_is_applied_by_the_catalog() -> None:
    error = FakeYouError(ErrorCode.SESSION_ID_INVALID, field="--meeting-id", value="a b")

    assert str(error) == (
        "invalid --meeting-id: 'a b'; use 1-128 letters, numbers, '_' or '-', "
        "starting with a letter or number"
    )


def test_exit_code_classification_is_deliberate() -> None:
    rejected = {code for code, spec in CATALOG.items() if spec.exit_code is ExitCode.INPUT_REJECTED}

    assert rejected == {
        ErrorCode.API_FORBIDDEN,
        ErrorCode.API_NOT_FOUND,
        ErrorCode.API_RATE_LIMITED,
        ErrorCode.API_TOKEN_MISSING,
        ErrorCode.API_UNAUTHORIZED,
        ErrorCode.AUDIO_RETENTION_DAYS_NOT_POSITIVE,
        ErrorCode.AUDIO_ROOT_MISSING,
        ErrorCode.ACCOUNT_EXISTS,
        ErrorCode.ACCOUNT_UNKNOWN,
        ErrorCode.ACCOUNT_SUBJECT_MISMATCH,
        ErrorCode.ACCOUNT_INVALID,
        ErrorCode.TWIN_EXISTS,
        ErrorCode.TWIN_UNKNOWN,
        ErrorCode.MEETING_IDENTITY_REQUIRED,
        ErrorCode.API_ORIGIN_REFUSED,
        ErrorCode.ACCOUNT_LIMIT_REACHED,
        ErrorCode.CALENDAR_NOT_CONNECTED,
        ErrorCode.CALENDAR_MEETING_UNKNOWN,
        ErrorCode.TWIN_JOIN_PROFILE_MISSING,
        ErrorCode.TWIN_JOIN_PROFILE_STALE,
        ErrorCode.AUTH_GOOGLE_DISABLED,
        ErrorCode.AUTH_GOOGLE_FAILED,
        ErrorCode.AUTH_EMAIL_UNVERIFIED,
        ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED,
        ErrorCode.AUTH_SIGN_UP_CLOSED,
        ErrorCode.API_TOKEN_UNKNOWN,
        ErrorCode.RECORD_RETENTION_DAYS_NOT_POSITIVE,
        ErrorCode.RECORD_ROOT_MISSING,
        ErrorCode.CALIBRATE_JOURNAL_LINE_INVALID,
        ErrorCode.CALIBRATE_JOURNAL_UNREADABLE,
        ErrorCode.CALIBRATE_MODEL_DIGEST_MISSING,
        ErrorCode.CALIBRATE_TRIAL_FLAGS_INVALID,
        ErrorCode.CALIBRATE_TRIAL_LABEL_INVALID,
        ErrorCode.CALIBRATE_TRIAL_NOT_OBJECT,
        ErrorCode.CALIBRATE_TRIAL_SCORES_INVALID,
        ErrorCode.CALIBRATE_TRIAL_SPEAKER_MISSING,
        ErrorCode.CHAT_THREAD_INVALID,
        ErrorCode.CONFIG_EMBEDDING_DIM_MISMATCH,
        ErrorCode.CONFIG_INVALID,
        ErrorCode.CONFIG_SECRET_MISSING,
        ErrorCode.CONFIG_UNKNOWN_KEY,
        ErrorCode.CONFIG_PERCEPTION_BASE_URL_REQUIRED,
        ErrorCode.DATABASE_URL_MISSING,
        ErrorCode.DECISION_LINEAGE_EXISTS,
        ErrorCode.DECISION_LINEAGE_REVISION_STALE,
        ErrorCode.DECISION_LINEAGE_DISABLED,
        ErrorCode.DATABASE_URL_SCHEME,
        ErrorCode.DEBRIEF_CONTEXT_INVALID,
        ErrorCode.DEBRIEF_CONTEXT_TOO_LARGE,
        ErrorCode.DEBRIEF_CONTEXT_UNREADABLE,
        ErrorCode.DEBRIEF_RECORD_MISSING,
        ErrorCode.DIAGNOSTICS_JOURNAL_MISSING,
        ErrorCode.DIARIZE_CORRECTION_MISSING,
        ErrorCode.DIARIZE_INPUT_UNREADABLE,
        ErrorCode.DIARIZE_STALE,
        ErrorCode.INPUT_INVALID,
        ErrorCode.MEETING_ALREADY_ENDED,
        ErrorCode.MEETING_AUDIO_REQUIRES_WORKER,
        ErrorCode.MEETING_BARGE_IN_REQUIRES_CONVERSE,
        ErrorCode.MEETING_BRIEF_REQUIRES_CONVERSE,
        ErrorCode.MEETING_BRIEF_REQUIRES_MEETING_ID,
        ErrorCode.MEETING_BRIEF_REQUIRES_PERSONA,
        ErrorCode.MEETING_BRIEF_REQUIRES_PROFILE,
        ErrorCode.MEETING_BRIEF_SCHEMA_INVALID,
        ErrorCode.MEETING_BRIEF_SCOPE_MISMATCH,
        ErrorCode.MEETING_BRIEF_TOO_LARGE,
        ErrorCode.MEETING_BRIEF_UNREADABLE,
        ErrorCode.MEETING_CONTEXT_DIFFERS,
        ErrorCode.MEETING_CONTEXT_TOO_LARGE,
        ErrorCode.MEETING_CONTEXT_UNREADABLE,
        ErrorCode.MEETING_CONVERSE_REQUIRES_AUDIO,
        ErrorCode.MEETING_DURATION_NOT_POSITIVE,
        ErrorCode.MEETING_HAS_CONVERSATION_WITHOUT_CONTEXT,
        ErrorCode.MEETING_LINK_INVALID,
        ErrorCode.MEETING_LOBBY_TIMEOUT_NOT_POSITIVE,
        ErrorCode.MEETING_MEMORY_NOT_ALLOWED_BRIEF_ONLY,
        ErrorCode.MEETING_MEMORY_REQUIRES_CONVERSE,
        ErrorCode.MEETING_MEMORY_REQUIRES_PERSONA,
        ErrorCode.MEETING_MEMORY_REQUIRES_RECALL_OR_INGEST,
        ErrorCode.MEETING_PERSONA_LANGUAGE_MISMATCH,
        ErrorCode.MEETING_SPEAK_REQUIRES_AUDIO,
        ErrorCode.MEETING_STARTED_WITH_BRIEF,
        ErrorCode.MEETING_UNFINISHED_SESSION,
        ErrorCode.MEETING_WAKE_PHRASE_REQUIRES_CONVERSE,
        ErrorCode.MEMORY_FORGET_SESSION_LIVE,
        ErrorCode.MEMORY_GROUP_ID_INVALID,
        ErrorCode.MEMORY_INGESTION_GROUP_MISMATCH,
        ErrorCode.MEMORY_PERSONA_UNREADABLE,
        ErrorCode.MEMORY_RECORD_MISSING,
        ErrorCode.OWNER_MODEL_ITEM_FORGOTTEN,
        ErrorCode.OWNER_MODEL_ITEM_RETIRED,
        ErrorCode.OWNER_MODEL_ITEM_UNKNOWN,
        ErrorCode.OWNER_MODEL_NOT_PROPOSED,
        ErrorCode.OWNER_MODEL_VALID_AT_FUTURE,
        ErrorCode.OWNER_MODEL_VALID_AT_INVALID,
        ErrorCode.PERCEPTION_PROVIDER_UNSUPPORTED,
        ErrorCode.PERCEPTION_RETENTION_DAYS_NOT_POSITIVE,
        ErrorCode.PERCEPTION_ROOT_MISSING,
        ErrorCode.PERSONA_IDENTITY_MISMATCH,
        ErrorCode.PERSONA_KNOWLEDGE_MOVED,
        ErrorCode.RECORD_VERSION_UNSUPPORTED,
        ErrorCode.REPLAY_SCALE_INVALID,
        ErrorCode.REPLAY_SESSION_MISSING,
        ErrorCode.SESSION_ID_INVALID,
        ErrorCode.VOICEPRINT_AUDIO_FORMAT_UNSUPPORTED,
        ErrorCode.VOICEPRINT_CALIBRATION_INVALID,
        ErrorCode.VOICEPRINT_CLIP_SILENT,
        ErrorCode.VOICEPRINT_CLIP_TOO_SHORT,
        ErrorCode.VOICEPRINT_CLIP_UNREADABLE,
        ErrorCode.VOICEPRINT_ENROLLMENT_GATE_INCOMPLETE,
        ErrorCode.VOICEPRINT_ENROLL_TOO_FEW_CLIPS,
        ErrorCode.VOICEPRINT_MODEL_DIGEST_MISMATCH,
        ErrorCode.VOICEPRINT_MODEL_PATH_MISSING,
        ErrorCode.VOICEPRINT_NOT_ENROLLED,
        ErrorCode.WORKER_JOB_KEYS_MISSING,
    }
    assert {code for code, spec in CATALOG.items() if spec.exit_code is ExitCode.INFRA_FAILURE} == {
        ErrorCode.API_JOB_TIMEOUT,
        ErrorCode.API_STREAM_CLOSED,
        ErrorCode.API_UNREACHABLE,
        ErrorCode.BROWSER_NODE_MISSING,
        ErrorCode.CALENDAR_SYNC_FAILED,
        ErrorCode.DATABASE_UNREACHABLE,
        ErrorCode.MEMORY_UNAVAILABLE,
        ErrorCode.PROVIDER_UNAVAILABLE,
    }
    assert {
        code for code, spec in CATALOG.items() if spec.exit_code is ExitCode.CALIBRATION_REJECTED
    } == {
        ErrorCode.CALIBRATE_COHORT_NO_SPREAD,
        ErrorCode.CALIBRATE_DEV_TRIALS_INCOMPLETE,
        ErrorCode.CALIBRATE_MARGINS_NO_VALLEY,
        ErrorCode.CALIBRATE_MARGIN_FLOOR_OUTSIDE_VALLEY,
        ErrorCode.CALIBRATE_NO_OPERATING_POINT,
        ErrorCode.CALIBRATE_RELIABILITY_EXCEEDS_BOUND,
        ErrorCode.CALIBRATE_THETA_OUTSIDE_VALLEY,
    }
    assert CATALOG[ErrorCode.INTERNAL_FAILURE].exit_code is ExitCode.FAILURE


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ErrorCode.RECORD_LOCKED, 409),
        (ErrorCode.DECISION_LINEAGE_LOCKED, 409),
        (ErrorCode.RECORD_LOCK_CORRUPT, 500),
        (ErrorCode.LEASE_LOST, 500),
        (ErrorCode.LEASE_LOCKED, 500),
        (ErrorCode.INTERNAL_FAILURE, 500),
    ],
)
def test_only_ordinary_lock_contention_answers_conflict(code: ErrorCode, status: int) -> None:
    assert http_status_for(_error(code)) == status


def test_held_record_lock_reaches_the_api_as_conflict_with_its_code(tmp_path: Path) -> None:
    record = tmp_path / "meeting" / "record.jsonl"

    with record_lock(record, purpose="forget"):
        with pytest.raises(RecordLockError, match="meeting record is locked") as contended:
            with record_lock(record, purpose="lineage"):
                pytest.fail("a held record lock must not be granted twice")

    assert contended.value.code is ErrorCode.RECORD_LOCKED
    assert http_status_for(contended.value) == 409
