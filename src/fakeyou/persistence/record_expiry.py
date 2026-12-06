import hashlib
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from fakeyou.persistence.files import write_atomically
from fakeyou.persistence.ingestion_status import record_lock
from fakeyou.persistence.layout import MeetingDir


class RecordExpiry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    schema_version: Literal["record_expiry/v1"]
    record_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    expired_at: AwareDatetime
    retention_days: Annotated[int, Field(gt=0)]


def read_record_expiry(record_path: Path) -> RecordExpiry | None:
    try:
        raw = MeetingDir.from_record_path(record_path).record_expiry.read_bytes()
    except FileNotFoundError:
        return None
    try:
        return RecordExpiry.model_validate_json(raw)
    except ValidationError:
        return None


def expire_record(record_path: Path, *, now: datetime, retention_days: int) -> RecordExpiry | None:
    with record_lock(record_path, purpose="retention"):
        try:
            raw = record_path.read_bytes()
        except FileNotFoundError:
            return None
        expiry = RecordExpiry(
            schema_version="record_expiry/v1",
            record_sha256=hashlib.sha256(raw).hexdigest(),
            expired_at=now,
            retention_days=retention_days,
        )
        write_atomically(
            MeetingDir.from_record_path(record_path).record_expiry,
            (expiry.model_dump_json(indent=2) + "\n").encode("utf-8"),
        )
        record_path.unlink()
        return expiry
