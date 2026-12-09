from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.persistence.files import write_atomically
from fakeyou.persistence.ingestion_status import record_lock
from fakeyou.persistence.layout import MeetingDir

LifecycleState = Literal["open", "done"]


class LifecycleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    state: LifecycleState
    updated_by: str
    updated_at: AwareDatetime


class ActionLifecycle(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Literal[1] = 1
    items: dict[str, LifecycleEntry] = Field(default_factory=dict)


def lifecycle_path(record_path: Path) -> Path:
    return MeetingDir.from_record_path(record_path).action_lifecycle


def read_lifecycle(path: Path) -> ActionLifecycle:
    try:
        raw = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return ActionLifecycle()
    try:
        return ActionLifecycle.model_validate_json(raw)
    except ValueError as error:
        raise FakeYouError(
            ErrorCode.DEBRIEF_ACTION_LIFECYCLE_CORRUPT, path=path, reason=type(error).__name__
        ) from error


def set_lifecycle_state(
    record_path: Path,
    record_id: str,
    state: LifecycleState,
    *,
    updated_by: str,
    updated_at: datetime | None = None,
) -> LifecycleEntry:
    path = lifecycle_path(record_path)
    with record_lock(record_path, purpose="debrief"):
        if not MeetingDir.from_record_path(record_path).debrief_json.exists():
            raise FakeYouError(ErrorCode.API_NOT_FOUND)
        current = read_lifecycle(path)
        entry = LifecycleEntry(
            state=state,
            updated_by=updated_by,
            updated_at=updated_at or datetime.now(UTC),
        )
        updated = current.model_copy(update={"items": {**current.items, record_id: entry}})
        write_atomically(path, updated.model_dump_json().encode("utf-8"))
        return entry
