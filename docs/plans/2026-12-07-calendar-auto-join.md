# Calendar auto-join and join reliability

Date: 2026-12-07. Builds on the accounts series (#338-#342).

## Owner decisions

- Calendar access is requested at Google sign-in itself: one consent screen for
  `openid email profile` and `calendar.readonly`, with offline access. There is no
  separate "connect calendar" step.
- The account's calendar twin attends every event that has a Google Meet link and that
  the owner accepted or organizes. The owner can skip one event or turn auto-join off.
- New and changed events are found by polling, not by Google push notifications.
- Join reliability is measured for every session, scheduled or not.

## Calendar access (PR A)

- The sign-in request asks for `calendar.readonly` with `access_type=offline` and
  `include_granted_scopes=true`. Google returns a refresh token on the first consent; a
  later sign-in without one keeps the stored token. `GET /v1/auth/google/start?consent=1`
  forces the consent screen when the stored token was revoked.
- The refresh token is stored encrypted with Fernet (`cryptography`) under
  `FAKEYOU_SIGN_IN__TOKEN_KEY`, in a new `calendar_connections` table: account, encrypted
  refresh token, granted scopes, connected time, last sync, last error, auto-join flag and
  the calendar twin (defaults to the account's first twin).
- `GET /v1/calendar` shows the connection; `PUT /v1/calendar` sets auto-join and the twin;
  `DELETE /v1/calendar` revokes the grant at Google and forgets the token. Revoking
  credentials does the same. A new grant without the calendar scope forgets it; retiring
  the calendar twin unsets it. `FAKEYOU_SIGN_IN__TOKEN_KEY` takes `new,old` keys to rotate.

## Join profiles (PR B)

- A session today carries its persona and flags in the create request. Auto-join needs
  them stored: `PUT /v1/twins/{id}/join-profile` saves a session template (persona,
  brief-free flags: audio, conversation, memory, wake phrase, lobby timeout, duration).
  A persona is required (a notetaker needs one), so auto-join skips a meeting, with the
  reason recorded, when the calendar twin has no profile. The default flags make a silent
  notetaker.
- Session creation moves out of the API route into one service used by the route and by
  the scheduler, so ownership checks, limits and snapshots stay identical.

## Polling and scheduling (PR C)

- The scheduler runs in the api process (a background task in its lifespan) because it
  shares the api's session service; a PostgreSQL advisory lock lets one replica lead each
  tick. It lists, for every connection with auto-join on, the events of the
  next 24 hours (`events.list`, `singleEvents=true`, ordered by start) and upserts them
  into `calendar_meetings`: account, event id, start, end, title, Meet link, organizer or
  response status, and the session it became.
- On every tick (`FAKEYOU_CALENDAR__TICK_SECONDS`) it starts a session for each kept event whose start
  is within `FAKEYOU_CALENDAR__JOIN_LEAD_SECONDS`, joins it, and records the meeting id.
  The event id makes the meeting id deterministic, so a retry never joins twice. Account
  limits apply as for any other session.
- `POST /v1/calendar/events/{id}/skip` and `/unskip` let the owner leave one event out.
- Settings: `FAKEYOU_CALENDAR__POLL_SECONDS`, `FAKEYOU_CALENDAR__TICK_SECONDS`,
  `FAKEYOU_CALENDAR__JOIN_LEAD_SECONDS`, `FAKEYOU_CALENDAR__LOOKAHEAD_HOURS`,
  `FAKEYOU_CALENDAR__REQUEST_TIMEOUT_SECONDS`.

## Join reliability (PR D)

- Every session records its join outcome once: when join was requested, when the twin
  was admitted (or the terminal reason when it never was), and for calendar meetings the
  scheduled start.
- `GET /v1/reliability/joins?days=7` reports per account: attempts, admitted, refused,
  lobby timeouts, failures by reason, admission rate, and p50/p95 time from request to
  admission and from scheduled start to admission. `fakeyou reliability` prints it.

## Order

1. PR A: calendar scope at sign-in, encrypted refresh token, calendar connection API.
2. PR B: join profiles and the shared session service.
3. PR C: polling, scheduling, skip.
4. PR D: join outcomes and the reliability report.
