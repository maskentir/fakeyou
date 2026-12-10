from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from fakeyou.api.google_calendar import GOOGLE_EVENTS_URL, GOOGLE_TOKEN_URL, GoogleCalendar
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import SignInSettings
from tests._error_support import message_pattern

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)
LINK = "https://meet.google.com/abc-defg-hij"
SIGN_IN = SignInSettings(
    google_client_id="client-1.apps.googleusercontent.com",
    google_client_secret=SecretStr("client-secret"),
)


def _event(event_id: str, **overrides: Any) -> dict[str, Any]:
    return {
        "id": event_id,
        "status": "confirmed",
        "summary": f"Meeting {event_id}",
        "start": {"dateTime": (NOW + timedelta(hours=1)).isoformat()},
        "end": {"dateTime": (NOW + timedelta(hours=2)).isoformat()},
        "hangoutLink": LINK,
        "organizer": {"email": "someone@example.com"},
        "attendees": [{"email": "rani@example.com", "self": True, "responseStatus": "accepted"}],
        **overrides,
    }


PAGES = [
    {
        "items": [
            _event("accepted"),
            _event("organized", organizer={"self": True}, attendees=[]),
            _event("declined", attendees=[{"self": True, "responseStatus": "declined"}]),
            _event("needs-action", attendees=[{"self": True, "responseStatus": "needsAction"}]),
            _event(
                "not-listed",
                organizer={"email": "someone@example.com"},
                attendees=[{"email": "other@example.com", "responseStatus": "accepted"}],
            ),
            _event(
                "organized-but-declined",
                organizer={"self": True},
                attendees=[{"self": True, "responseStatus": "declined"}],
            ),
            _event("tentative", attendees=[{"self": True, "responseStatus": "tentative"}]),
            _event("cancelled", status="cancelled"),
            _event("no-link", hangoutLink=None),
            _event("all-day", start={"date": "2026-12-08"}, end={"date": "2026-12-09"}),
        ],
        "nextPageToken": "page-2",
    },
    {
        "items": [
            _event(
                "conference",
                hangoutLink=None,
                conferenceData={"entryPoints": [{"entryPointType": "video", "uri": LINK}]},
            )
        ]
    },
]


class GoogleDouble:
    def __init__(self, token_status: int = 200, token_error: str = "invalid_grant") -> None:
        self.token_status = token_status
        self.token_error = token_error
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == GOOGLE_TOKEN_URL:
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": self.token_error})
            return httpx.Response(200, json={"access_token": "access-1", "expires_in": 3599})
        assert str(request.url).startswith(GOOGLE_EVENTS_URL)
        page = 1 if request.url.params.get("pageToken") == "page-2" else 0
        return httpx.Response(200, json=PAGES[page])


async def test_only_non_declined_meet_events_with_times_are_kept_across_pages() -> None:
    google = GoogleDouble()
    calendar = GoogleCalendar(SIGN_IN, 5.0, transport=httpx.MockTransport(google))

    events = await calendar.events("1//refresh", NOW, NOW + timedelta(hours=24))

    assert [event.event_id for event in events] == [
        "accepted",
        "organized",
        "needs-action",
        "not-listed",
        "tentative",
        "conference",
    ]
    assert {event.event_id: event.attended for event in events} == {
        "accepted": True,
        "organized": True,
        "needs-action": False,
        "not-listed": False,
        "tentative": False,
        "conference": True,
    }
    assert {event.meet_link for event in events} == {LINK}
    token_request, first_page, _second = google.requests
    assert b"grant_type=refresh_token" in token_request.content
    assert b"refresh_token=1%2F%2Frefresh" in token_request.content
    assert first_page.headers["authorization"] == "Bearer access-1"
    assert first_page.url.params["singleEvents"] == "true"
    assert first_page.url.params["timeMin"] == NOW.isoformat()


async def test_a_revoked_grant_is_a_sync_failure_that_says_so() -> None:
    calendar = GoogleCalendar(
        SIGN_IN, 5.0, transport=httpx.MockTransport(GoogleDouble(token_status=400))
    )

    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.CALENDAR_SYNC_FAILED)
    ) as error:
        await calendar.events("1//refresh", NOW, NOW + timedelta(hours=24))

    assert "calendar access revoked" in str(error.value)
    assert "1//refresh" not in str(error.value)


async def test_a_misconfigured_client_is_not_reported_as_revoked() -> None:
    double = GoogleDouble(token_status=401, token_error="invalid_client")
    calendar = GoogleCalendar(SIGN_IN, 5.0, transport=httpx.MockTransport(double))

    with pytest.raises(FakeYouError, match="token refresh refused: invalid_client"):
        await calendar.events("1//refresh", NOW, NOW + timedelta(hours=24))


async def test_a_page_that_is_not_json_is_a_sync_failure() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "access-1"})
        return httpx.Response(200, text="<html>maintenance</html>")

    calendar = GoogleCalendar(SIGN_IN, 5.0, transport=httpx.MockTransport(broken))

    with pytest.raises(FakeYouError, match="unexpected Google response"):
        await calendar.events("1//refresh", NOW, NOW + timedelta(hours=24))
