import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.api.reliability import join_report
from fakeyou.cli.client import ClientSettings
from fakeyou.cli.reliability import show_join_reliability
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
from fakeyou.db.calendar import CalendarEvent, CalendarMeetingStore, DueWindow, SyncWindow
from fakeyou.db.session_status import JoinRecord, PhaseUpdate, SessionStatusStore
from fakeyou.foundation.taxonomy import TerminalReason
from tests.test_api_sessions import SESSION_PAYLOAD, ApiHarness

NOW = datetime.now(UTC).replace(microsecond=0)
LINK = "https://meet.google.com/abc-defg-hij"


def _record(
    meeting_id: str,
    *,
    admitted_after: float | None = None,
    reason: TerminalReason | None = None,
    scheduled_before: float | None = None,
) -> JoinRecord:
    requested = NOW - timedelta(hours=1)
    return JoinRecord(
        meeting_id=meeting_id,
        join_requested_at=requested,
        admitted_at=None
        if admitted_after is None
        else requested + timedelta(seconds=admitted_after),
        phase="ended" if reason is not None else ("active" if admitted_after else "joining"),
        terminal_reason=reason,
        scheduled_at=None
        if scheduled_before is None
        else requested + timedelta(seconds=scheduled_before),
    )


def test_the_join_report_separates_admissions_failures_withdrawals_and_waits() -> None:
    records = [
        _record("fast", admitted_after=10, scheduled_before=0),
        _record("slow", admitted_after=50, scheduled_before=20),
        _record("timeout", reason="lobby_timeout_reached"),
        _record("denied", reason="denied_by_host"),
        _record("stopped", reason="stopped_by_owner"),
        _record("waiting"),
    ]

    report = join_report(records, 7)

    assert (report.attempts, report.admitted, report.waiting, report.withdrawn) == (6, 2, 1, 1)
    assert report.not_admitted == {"denied_by_host": 1, "lobby_timeout_reached": 1}
    assert report.admission_rate == 0.5
    assert report.time_to_admission is not None
    assert (report.time_to_admission.count, report.time_to_admission.p50_seconds) == (2, 30.0)
    assert report.time_to_admission.p95_seconds == pytest.approx(48.0)
    assert report.lateness_after_scheduled_start is not None
    assert report.lateness_after_scheduled_start.p50_seconds == 20.0


def test_an_empty_window_reports_no_rate() -> None:
    report = join_report([], 7)

    assert (report.attempts, report.admission_rate, report.time_to_admission) == (0, None, None)


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
    harness = ApiHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_the_api_reports_only_the_callers_joins(api: ApiHarness) -> None:
    created = await api.post("/v1/sessions", json={**SESSION_PAYLOAD, "meeting_id": "mine"})
    await api.post(f"/v1/sessions/{created.json()['meeting_id']}/join")
    await api.status.record_phase("mine", PhaseUpdate("admitted", datetime.now(UTC)))
    await api.status.create("theirs", "rival_owner", NOW, payload={})
    await api.status.desire("theirs", "joined", NOW)

    response = await api.get("/v1/reliability/joins?days=1")
    invalid = await api.get("/v1/reliability/joins?days=0")

    assert response.status_code == 200
    assert (response.json()["attempts"], response.json()["admitted"]) == (1, 1)
    assert invalid.status_code == 400


async def test_join_timings_are_kept_from_the_first_request_and_admission_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    sessions = SessionStatusStore(migrated_async_engine)
    accounts = AccountStore(migrated_async_engine)
    meetings = CalendarMeetingStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), NOW)
    starts = NOW + timedelta(seconds=30)
    event = CalendarEvent("standup", "Standup", LINK, starts, starts + timedelta(hours=1))
    await meetings.sync("rani", [event], SyncWindow(NOW, NOW + timedelta(days=1), NOW))
    [due] = await meetings.due(DueWindow(NOW, timedelta(minutes=1), timedelta(minutes=5)))
    await meetings.claim(due, "cal_standup", NOW)
    await sessions.create("cal_standup", "rani", NOW)
    await sessions.create("manual", "rani", NOW)

    await sessions.join_within("cal_standup", "rani", 2, NOW)
    await sessions.desire("cal_standup", "stopped", NOW + timedelta(seconds=5))
    await sessions.desire("cal_standup", "joined", NOW + timedelta(seconds=10))
    await sessions.record_phase(
        "cal_standup", PhaseUpdate("admitted", starts + timedelta(seconds=4))
    )
    await sessions.record_phase("cal_standup", PhaseUpdate("active", starts + timedelta(seconds=9)))
    records = await sessions.join_records("rani", NOW - timedelta(minutes=1))

    [record] = records
    assert record.join_requested_at == NOW
    assert record.admitted_at == starts + timedelta(seconds=4)
    assert record.scheduled_at == starts


async def test_the_cli_prints_the_report_from_the_api(
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(str(request.url))
        return httpx2.Response(200, json={"attempts": 3, "admitted": 2})

    settings = ClientSettings(base_url="http://api.test", token="t")

    await show_join_reliability(settings, days=3, transport=httpx2.MockTransport(handler))

    assert seen == ["http://api.test/v1/reliability/joins?days=3"]
    assert json.loads(capsys.readouterr().out) == {"attempts": 3, "admitted": 2}
