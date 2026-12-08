# Configuration

Every setting is an environment variable under the `FAKEYOU_` prefix with `__`
nesting, declared in one schema and validated strictly — an unknown key is a hard
error rather than a silent no-op. Copy `.env.example` and fill it in.

```sh
FAKEYOU_STT__API_KEY=...            # Muse
FAKEYOU_TTS__API_KEY=...            # Cartesia or MiniMax
FAKEYOU_REPLY__API_KEY=...          # reply model
FAKEYOU_DATABASE__URL=postgresql://fakeyou:...@postgres:5432/fakeyou
FAKEYOU_MEMORY__STORE__PASSWORD=...
```

The twin's replies use up to three model roles, each its own `FAKEYOU_<ROLE>__*` block:

| Role | Used for |
| --- | --- |
| `reply` | Small, fast model: every model call, unless a role below takes it |
| `reply_strong` | Large model for the call that composes an answer from evidence: a memory recall, a closer look at the screen or a camera, a meeting view the twin asked for itself, or memory prefetched for this turn that found facts. The view attached to every call does not count. Leave it empty to answer every turn with `reply` |
| `reply_fallback` | A turn whose model call failed |
| `turn_judge.model` | Deciding, for every line, whether it is meant for the twin and whether the twin answers. Leave it empty to judge with `reply` |

The turn judge reads the recent conversation from the meeting record, the twin's own
lines included, and starts judging on the live transcript while the speaker is still
talking. When it cannot answer in time the twin replies only to a line that names it.

A critic reads every contribution nobody asked for and every opinion or proposal in an
answer, and asks whether the owner would say it, whether it is worth interrupting for,
whether a guess is spoken as a guess, whether it rests on the sources it cites, whether it
adds anything and whether it is on topic. It runs on the `turn_judge.model` role and
waits for its verdict before the words are spoken, so a plain factual answer pays
nothing for it. Its confidence floor is `FAKEYOU_PERCEPTION__ATTENTION__CRITIC_CONFIDENCE`.

The twin's voice can have a fallback too: `FAKEYOU_TTS_FALLBACK__*` takes the same keys as
`FAKEYOU_TTS__*`. A sentence the main provider fails before any audio is spoken by the
fallback instead. When the main provider runs out of credit or rejects the key, the rest of
the session speaks through the fallback; any other fault is tried on the main provider again
at the next sentence. Leave it empty to have no fallback.

The answer to a line that names the twin starts as soon as the final transcript
arrives, while the turn judge is still deciding (`FAKEYOU_CONVERSATION__SPECULATIVE_REPLIES`,
on by default). Nothing is spoken and no reply effect (louder, shorter, language) applies
until the judge admits the turn; a turn the judge silences, or plans differently (a look at
the screen or a camera, a Meet action, a chat reply, leaving, an owner claim), drops the
draft and answers as before. Set it to `false` to start every answer after the judge.

When `reply_strong` is set, the response budget
(`FAKEYOU_CONVERSATION__RESPONSE_TIMEOUT_SECONDS`) is checked against it instead of
`reply`.

A Google role (`provider=google`) thinks at `REASONING_EFFORT=minimal` unless you set
another level. Some Gemini models reject `minimal` (for example `gemini-3.8-flash`, whose
lowest level is `low`), so set `FAKEYOU_<ROLE>__REASONING_EFFORT=low` for them. A
worker checks the models of its role when it starts — `sessions`: reply, strong,
fallback and turn judge; `debrief`: debrief and fallback — and refuses to start on a
level its model does not support, instead of failing every meeting later.

The persona's `ai_disclosure` sets when the twin says it is an AI: `when_asked`
(the persona default) or `upfront`, the first time it speaks; new join profiles
created in web Setup start at `upfront`. Either way it answers honestly when
asked and never claims to be human; no value lets it deny being an AI. Its
Google Meet name always carries `(AI)`.

Raw transcripts (`record.jsonl`) are deleted after
`FAKEYOU_RECORDS__TRANSCRIPT_RETENTION_DAYS` days (default 90), counted from the
record's last write. The debrief worker runs the purge daily at 03:17. Debriefs and
the decisions they hold are kept until the owner deletes them: each debrief already
carries the source entries it cites, so it stays readable with status
`source_expired`. Before deleting a transcript the purge writes
`record-expiry.json` with the transcript's SHA-256, and a debrief is served only
when that hash matches the one it was generated from. A `source_expired` debrief
can no longer be regenerated or backfilled.

The name the twin joins Meet under always ends in `(AI)`, for example `Rani (AI)`,
so everyone in the call can see an AI is present even when it never speaks. The
label is added once (a name already ending in `(AI)` is left alone) and only to
the Meet name: participants still address the twin by its plain name. No setting
turns it off.

The twin knocks on a meeting once. `FAKEYOU_MEETING__LOBBY_TIMEOUT_SECONDS` is the whole
wait for admission, and a lobby that runs out ends the session as `lobby_timeout_reached`
instead of knocking again. `FAKEYOU_MEETING__JOIN_MAX_ATTEMPTS` and the
`FAKEYOU_MEETING__JOIN_RETRY_*` backoff only cover failures before the knock: opening the
page, typing the name, finding the join button.

Machine-suggested decision lineage defaults to off in code; `.env.example` turns it on
(`FAKEYOU_LINEAGE__ENABLED=true`) by the owner's decision of 2026-12-06, although its
held-out evaluation gate failed (`docs/plans/2026-12-06-dm2b-integration.md`). Every
suggestion stays pending until the owner reviews it. When on, a run compares each claim of a
meeting with the earlier claims of the same twin: it ranks them with the memory embedder
(`FAKEYOU_MEMORY__EMBEDDER__*`), classifies with the `debrief` model role (prompt v3,
validator v3), and makes at most `FAKEYOU_LINEAGE__MAX_CALLS_PER_MEETING` model calls,
one per claim. The `lineage` worker role runs these jobs; a fresh debrief queues one.

People sign in with Google. Create an OAuth client of type "Web application" in the
Google Cloud console, register `FAKEYOU_SIGN_IN__GOOGLE_REDIRECT_URL` as its redirect URI,
and set `FAKEYOU_SIGN_IN__GOOGLE_CLIENT_ID`, `FAKEYOU_SIGN_IN__GOOGLE_CLIENT_SECRET`, a
random `FAKEYOU_SIGN_IN__STATE_SECRET` (it signs the short-lived sign-in cookie) and a
`FAKEYOU_SIGN_IN__TOKEN_KEY` from `python -c "from cryptography.fernet import Fernet;
print(Fernet.generate_key().decode())"` (it encrypts the stored calendar refresh tokens).
To rotate it, put the new key first and keep the old one after a comma
(`new,old`): tokens are sealed with the first key and opened with any. Enable the Google Calendar API for the OAuth
client's project and add the `calendar.readonly` scope to its consent screen. Sign-in
stays off while the client id is empty; personal tokens from `fakeyou accounts token`
keep working either way. A first sign-in binds an existing account through its one-time
invite link, or by email when Google manages that email (a `gmail.com` address, or a
Workspace domain that matches the email); admin accounts always need the latter. Otherwise
it creates an account and one twin, but only while
`FAKEYOU_SIGN_IN__OPEN_SIGN_UP` is on (the code default is off). The sign-in cookies are `Secure`: Chrome
and Firefox accept them on `http://127.0.0.1`, Safari only over https. A sign-in session
lasts `FAKEYOU_SIGN_IN__SESSION_DAYS` and ends the browser at `FAKEYOU_SIGN_IN__WEB_ORIGIN`.
A request that signs in with the session cookie and changes state (POST, PUT, PATCH,
DELETE) must send an `Origin` header equal to `FAKEYOU_SIGN_IN__WEB_ORIGIN`; requests
with a personal token are not checked.

Every account except an admin works within `FAKEYOU_LIMITS__*`: at most
`TWINS_PER_ACCOUNT` active twins, `LIVE_MEETINGS_PER_ACCOUNT` meetings joined at once and
`LIVE_MINUTES_PER_DAY` minutes in meetings per UTC day. Joining reserves time: a meeting
that ended counts from admission to its end, one in progress or still waiting counts for
its whole duration, and a join with under a minute left is refused; otherwise the session
is capped to what is left, also when a crashed session is recovered,
and per UTC day at most `MEETINGS_PER_DAY` new sessions, `DEBRIEFS_PER_DAY` debriefs,
`ANSWERS_PER_DAY` decision answers, `LINEAGE_RUNS_PER_DAY` lineage and approval-flag runs,
`INGESTIONS_PER_DAY` memory ingestions and `REEMBEDS_PER_DAY` re-embeddings. The daily
counts live in PostgreSQL, so every api replica shares them; a request past a limit
answers `account.limit_reached` (429). A client address (IPv6 by its /64) that presents more than
`FAILED_SIGN_INS_PER_MINUTE` wrong tokens or cookies in a minute gets `api.rate_limited`
instead of `api.unauthorized`; a correct credential from that address still works. The
count is per api replica. Behind a proxy or ingress, set `FAKEYOU_API__FORWARDED_ALLOW_IPS`
to the proxy addresses so the api sees each client's own address from
`X-Forwarded-For`; otherwise every client shares the proxy's address. A meeting may not
ask for a `duration` longer than `FAKEYOU_MEETING__SESSION_DURATION_SECONDS`.
