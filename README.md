<a href="https://github.com/maskentir/fakeyou"><img src="assets/readme/hero.svg" width="100%" alt="Fakeyou: an open-source, self-hosted AI twin for Google Meet. It listens, speaks when it is addressed, and remembers what your team decided."></a>

<p align="center">
  <a href="https://github.com/maskentir/fakeyou/stargazers"><img src="assets/readme/cta-star.svg" height="40" alt="Star Fakeyou on GitHub"></a>
  <a href="#quickstart"><img src="assets/readme/cta-quickstart.svg" height="40" alt="Quickstart"></a>
  <a href="#architecture"><img src="assets/readme/cta-architecture.svg" height="40" alt="Architecture"></a>
  <a href="#contributing"><img src="assets/readme/cta-contribute.svg" height="40" alt="Contribute"></a>
</p>

Fakeyou is an AI twin that joins a Google Meet call as a named participant. It
transcribes every speaker, answers when it is addressed and stays quiet when it is
not. After the call it turns what it heard into a memory graph, a source-backed
debrief and a register of the decisions the meeting recorded, so the next meeting
starts from what was actually said.

It runs on your own infrastructure under the Apache-2.0 license and calls only the
speech and model providers you configure.

> [!IMPORTANT]
> Fakeyou is experimental and under active development. It supports Google Meet only
> and is not yet ready to stand in for a person in important meetings. See
> [Project direction](#project-direction) for what is shipped and what is not.

## Why Fakeyou exists

<img src="assets/readme/why.svg" width="100%" alt="A three-panel comic: on Tuesday the team decides; on Thursday nobody remembers who said it; next sprint the team decides it again. Decisions should outlive the meeting.">

Engineering teams make most of their decisions out loud. The call ends, and what
remains is a recording nobody replays, a summary that lost who said what, and a
memory that differs from person to person. Weeks later the same question returns,
and the team cannot tell whether it was settled, by whom, or on what grounds.

Transcription tools capture the words but never take part. Note-taking tools
summarise after the fact but were never in the room. Fakeyou starts from the room:
the twin attends, decides when a line is meant for it, and keeps an evidence trail
from every claim back to the words that support it. A participant saying "the owner
approved it" stays a claim with a quote and a speaker label; it never becomes an
approval.

## Capabilities

<img src="assets/readme/capabilities.svg" width="100%" alt="Eight comic cards: attends, listens, judges, speaks, remembers, debriefs, records and forgets.">

| Capability | What the code does today |
| --- | --- |
| **Attends** | Joins Google Meet through CloakBrowser as a named guest, raises and lowers its hand, and posts to chat; with calendar auto-join on, it also joins its calendar events on its own |
| **Listens** | Streams speech-to-text with speaker diarization (Muse) and removes the twin's own playback from the transcript |
| **Judges** | A turn judge decides, for every line, whether it is meant for the twin and whether the twin should answer |
| **Speaks** | Streams the reply sentence by sentence through Cartesia, MiniMax, ElevenLabs or OpenAI voices, and stops when someone talks over it |
| **Remembers** | Ingests each meeting record into a Graphiti memory graph per owner and twin, and recalls it before the reply model is called |
| **Debriefs** | Writes debriefs in a background worker; every item cites the transcript entries it comes from |
| **Records** | Lists decision claims, proposals, action items and open questions across meetings with their quotes (`GET /v1/decisions`), and links related, contradicting or superseding claims through curated decision lineage |
| **Forgets** | Erases a meeting and everything derived from it, or only the derived memory |

The owner follows along in the web app the api serves: live meeting status, the
streamed transcript and the twin's own speech, upcoming calendar meetings,
debriefs, decisions, the owner model and daily usage against its limits.

Experimental: perception of the shared screen, chat and meeting signals, voiceprint
enrollment (off by default), verified-name calibration, and machine-suggested
decision lineage for owner review. Lineage suggestions default off in code; the
shipped `.env.example` turns them on by the owner's decision, and every suggestion
stays pending until the owner reviews it. Speaking proactively about what the twin
sees is not enabled.

## Architecture

<img src="assets/readme/architecture.svg" width="100%" alt="Fakeyou architecture: the owner uses the web app, CLI or HTTP client over HTTPS; inside your infrastructure the api serves the web app and REST API, background jobs and session state live in PostgreSQL, live session events stream over Redis, and the worker roles join Google Meet and call the providers you configure, sharing PostgreSQL, Neo4j with Graphiti, the meeting records, RustFS and a local embeddings service.">

Fakeyou is one API gateway and a set of worker roles, each its own process with its
own resource budget, so a slow debrief cannot affect a live meeting.

| Component | Responsibility |
| --- | --- |
| `api` | Serves the web app plus the REST and event-stream API for accounts, twins, calendar, sessions, debriefs, decisions, owner model and forget; browser sessions use a cookie, other clients a personal token |
| PostgreSQL jobs | Background jobs run on Procrastinate over PostgreSQL; session desired state and snapshots live there too |
| Redis streams | Live session events toward the api and web app, plus short-lived session overrides |
| `worker-sessions` | One meeting at a time under Compose: browser, audio, speech-to-text, turn judge, replies and voice |
| `worker-launcher` | Under Kubernetes, starts one Job per session instead of a long-lived sessions worker; a replacement Job resumes the session from its stored segments when a worker dies |
| `worker-ingestion` | Turns a meeting record into memory graph episodes |
| `worker-debrief` | Writes the source-backed debrief that the decision register reads |
| `worker-reembed` | Refreshes memory graph embeddings |
| `worker-lineage` | Suggests decision lineage for owner review; idle while `FAKEYOU_LINEAGE__ENABLED` is off |
| PostgreSQL | Accounts, twins, tokens, calendar connections, sessions, jobs and owner model revisions |
| Neo4j + Graphiti | Memory graph per owner and twin |
| Meeting records | Transcript record, debrief and decision lineage per meeting; record and journal segments sync to object storage so a replacement worker can resume |
| RustFS | S3-compatible storage for session record and journal segments |
| Embeddings | Local text-embeddings inference service |

<img src="assets/readme/lifecycle.svg" width="100%" alt="One meeting, start to memory: during the call worker-sessions joins, listens, judges and speaks; after the call background workers keep the record, ingest it, write a debrief and extract decision claims; the memory is recalled in the next meeting.">

## Quickstart

<img src="assets/readme/quickstart.svg" width="100%" alt="Run it yourself. You need Docker, uv, Node.js 22 or newer and Python 3.12.">

You need Docker with Compose, [`uv`](https://docs.astral.sh/uv/), Node.js 22 or
newer and Python 3.12. Joining a meeting also needs accounts with the speech and
model providers you choose.

**1. Install and configure.**

```sh
git clone https://github.com/maskentir/fakeyou.git && cd fakeyou
uv sync --locked --all-groups
npm ci --ignore-scripts
cp .env.example .env
```

In `.env`, set `POSTGRES_PASSWORD` and put the same password in
`FAKEYOU_DATABASE__URL` (replacing `ISI_POSTGRES_PASSWORD`), set
`FAKEYOU_MEMORY__STORE__PASSWORD`, and fill in the API key of every provider role
you use. The storage bucket and host endpoint are already set for the local RustFS,
whose access keys may stay empty. Account tokens are not env keys: step 3 issues
the first one. For Google sign-in and calendar access, also fill the
`FAKEYOU_SIGN_IN__*` block. The comments in `.env.example` describe each key, and
[docs/configuration.md](docs/configuration.md) covers the model roles.

**2. Start the stores and prepare them.**

```sh
docker compose --profile embeddings up -d postgres redis neo4j embeddings rustfs
uv run fakeyou db upgrade
uv run fakeyou storage init
```

The default embeddings image is built for ARM64. On an x86-64 host, set
`FAKEYOU_COMPOSE_EMBEDDINGS_IMAGE` to a CPU image for your architecture.

**3. Start the api and the workers, then create the memory indexes.**

```sh
docker compose up -d api worker-sessions worker-ingestion worker-debrief worker-reembed
uv run fakeyou db upgrade
uv run fakeyou accounts create --account-id local_owner --email you@example.com --name You --admin
uv run fakeyou accounts twin local_owner --twin-id local_twin --name "Fakeyou Twin"
uv run fakeyou accounts token local_owner --name laptop
export FAKEYOU_API_TOKEN=fyt_...
uv run fakeyou memory-init
uv run fakeyou check
```

The bootstrap writes to PostgreSQL directly; afterwards people sign in with Google
and manage their own twins and tokens.

**4. Send the twin into a meeting.** The `owner_id` is your account and the
`twin_id` one of its twins.

```sh
curl -X POST http://127.0.0.1:8000/v1/sessions \
  -H "Authorization: Bearer $FAKEYOU_API_TOKEN" -H 'content-type: application/json' \
  -d '{"link":"https://meet.google.com/abc-defg-hij","meeting_id":"standup-1","title":"Daily standup",
       "owner_id":"local_owner","twin_id":"local_twin","twin_name":"Fakeyou Twin",
       "audio":true,"conversation":true,"memory":true,
       "persona":{"owner_id":"local_owner","twin_id":"local_twin",
                  "display_name":"Fakeyou Twin","role":"Project coordinator",
                  "language":"en","allowed_tools":["recall_meeting_context"],
                  "ingest_transcripts":true}}'

curl -X POST http://127.0.0.1:8000/v1/sessions/standup-1/join \
  -H "Authorization: Bearer $FAKEYOU_API_TOKEN" -H 'content-type: application/json' -d '{}'
```

Follow it with `curl -N http://127.0.0.1:8000/v1/sessions/standup-1/events`, read the
report at `/v1/sessions/standup-1/report`, and stop it with
`POST /v1/sessions/standup-1/stop`, each with the same `Authorization` header. The
same flow exists in the web app at `http://127.0.0.1:8000/` after signing in,
including sending a twin from an upcoming calendar meeting.

<details>
<summary><strong>API reference</strong></summary>

API clients send `Authorization: Bearer <token>` with a personal account token;
the web app uses the signed-in browser session cookie instead. Admin routes need
an account with the admin flag either way.
The running api serves interactive documentation at `http://127.0.0.1:8000/docs`, and
[docs/api.md](docs/api.md) describes the decision, lineage and owner model behaviour.

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/v1/auth/google/start` | Sign in with Google; `/callback` sets the session cookie |
| `POST` | `/v1/auth/logout` | End the browser session |
| `GET` | `/v1/me` | The signed-in account and its twins |
| `GET` | `/v1/me/usage` | What the account spent today against each daily limit |
| `GET` `POST` | `/v1/twins` | List or create twins |
| `DELETE` | `/v1/twins/{id}` | Retire a twin |
| `GET` `PUT` `DELETE` | `/v1/twins/{id}/join-profile` | How the twin joins meetings it is sent to on its own |
| `GET` `POST` | `/v1/tokens` | List or issue personal tokens; the secret is shown once |
| `DELETE` | `/v1/tokens/{id}` | Revoke a token |
| `DELETE` | `/v1/me/credentials` | Revoke every token and browser session of the account |
| `GET` `PUT` `DELETE` | `/v1/calendar` | The Google Calendar connection: auto-join and its twin, or forget it |
| `GET` | `/v1/calendar/meetings` | Upcoming calendar meetings and what auto-join did with each |
| `POST` | `/v1/calendar/meetings/{event}/skip` | Leave one meeting out, or `/unskip` |
| `GET` | `/v1/reliability/joins?days=7` | How often and how fast the twin got into meetings |
| `POST` | `/v1/sessions` | Register a meeting and its persona |
| `POST` | `/v1/sessions/{id}/join` | Send the twin in |
| `POST` | `/v1/sessions/{id}/stop` | Stop the twin |
| `GET` | `/v1/sessions/{id}` | Current phase |
| `GET` | `/v1/sessions/{id}/events` | Live event stream |
| `GET` | `/v1/sessions/{id}/report` | Session report |
| `POST` | `/v1/sessions/{id}/ingestions` | Queue memory ingestion |
| `GET` | `/v1/sessions/{id}/ingestion` | The meeting's latest ingestion outcome |
| `GET` | `/v1/jobs/{id}` | One ingestion job's outcome |
| `POST` | `/v1/sessions/{id}/debriefs` | Queue a debrief |
| `GET` | `/v1/sessions/{id}/debrief` | Debrief status and report |
| `GET` | `/v1/decisions` | Decision register across meetings, with quotes |
| `GET` | `/v1/decisions/{record}/lineage` | One record's compared relationships, with both evidence trails |
| `PUT` | `/v1/decisions/lineage/{id}` | Publish a curated `decision_lineage/v1` document for one meeting |
| `POST` | `/v1/twins/{id}/reembeddings` | Queue an embedding refresh |
| `GET` | `/v1/twins/{id}/owner-model` | Active owner model, or `?version=` |
| `POST` | `/v1/twins/{id}/owner-model` | Add an item |
| `POST` | `/v1/twins/{id}/owner-model/imports` | Import persona facts and preferences once |
| `POST` | `/v1/twins/{id}/owner-model/items/{item}/revisions` | Revise an item |
| `POST` | `/v1/twins/{id}/owner-model/items/{item}/retire` | Retire an item, keeping its history |
| `DELETE` | `/v1/twins/{id}/owner-model/items/{item}` | Forget an item and erase its content |
| `GET` | `/v1/twins/{id}/owner-model/items/{item}` | Revision history |
| `GET` | `/v1/twins/{id}/owner-model/proposals` | Learned items awaiting a decision |
| `POST` | `/v1/twins/{id}/owner-model/proposals/{revision}/approve` | Approve, or `/reject` |
| `POST` | `/v1/sessions/{id}/forget` | Erase a meeting; `keep_record: true` erases derived memory only |
| `POST` | `/v1/admin/memory-init` | Create Graphiti indexes |
| `GET` | `/v1/admin/check` | Effective configuration, with secrets masked |
| `GET` `POST` | `/v1/admin/accounts` | List accounts, or invite one and get its one-time sign-in link |
| `PUT` | `/v1/admin/accounts/{id}/admin` | Grant or withdraw the admin flag |

</details>

<details>
<summary><strong>Web UI</strong></summary>

The web app lives in `web/` (Vite, React, TanStack Router and Query, Tailwind, shadcn).
The api image builds it and serves it from the same origin, so the Google sign-in cookie
works without CORS: open `http://127.0.0.1:8000/` once the api runs.

To work on it, keep the api running on port 8000 and start the dev server, which proxies
`/v1` to the api:

```sh
npm run dev --workspace web
```

Open `http://127.0.0.1:5173/`. Google sign-in returns to `FAKEYOU_SIGN_IN__WEB_ORIGIN`
(the api); the session cookie belongs to `127.0.0.1`, so the dev server sees it too.

When an api route changes, regenerate the OpenAPI document and the typed client; a Python
test and the Node CI job fail while either is stale:

```sh
uv run python -m fakeyou.api.openapi_export
npm run api --workspace web
```

`npm run lint`, `npm run typecheck`, `npm test` and `npm run build` take `--workspace web`
the same way.

</details>

<details>
<summary><strong>CLI reference</strong></summary>

The `fakeyou` command is a client of the same api. It reads your personal token from
`FAKEYOU_API_TOKEN`; admin commands need an account with the admin flag. Run it with
`uv run fakeyou`, or activate the virtual environment that `uv sync` created.

```sh
fakeyou check
fakeyou memory-init
fakeyou join https://meet.google.com/abc-defg-hij --meeting-id standup-1 --owner-id local_owner --twin-id local_twin --audio --converse
fakeyou report --meeting-id standup-1
fakeyou reliability --days 7
fakeyou debrief --meeting-id standup-1
fakeyou brief standup-1 --persona .runtime/audio/persona.json
fakeyou memory-ingest --meeting-id standup-1
fakeyou memory-forget --meeting-id standup-1
fakeyou memory-reembed
fakeyou owner-model import --persona .runtime/audio/persona.json
fakeyou owner-model add position release "Ship the beta after the load test passes" --persona .runtime/audio/persona.json
fakeyou owner-model add fact acme-renewal "The Acme renewal closes on 3 March" --valid-at 2026-02-01T00:00:00+00:00 --persona .runtime/audio/persona.json
fakeyou owner-model revise ITEM_ID fact acme-renewal "The Acme renewal closes on 28 February" --valid-at 2026-02-10T00:00:00+00:00 --persona .runtime/audio/persona.json
fakeyou owner-model retire ITEM_ID --persona .runtime/audio/persona.json
fakeyou owner-model forget ITEM_ID --persona .runtime/audio/persona.json
fakeyou owner-model show --persona .runtime/audio/persona.json
fakeyou owner-model proposals --persona .runtime/audio/persona.json
fakeyou decisions import-lineage --file lineage.json
fakeyou decisions lineage RECORD_ID
fakeyou worker start https://meet.google.com/abc-defg-hij --meeting-id standup-1 --audio
fakeyou worker status standup-1
fakeyou worker stop standup-1
fakeyou diarize run --meeting-id standup-1
fakeyou diarize show --meeting-id standup-1
fakeyou audio purge-expired --days 30
fakeyou perception purge-expired --days 30
fakeyou db upgrade
fakeyou db status
fakeyou storage init
```

`db upgrade`, `storage init`, the `purge-expired` retention sweeps, `diarize show`,
`calibrate` and `voiceprint` run on the host rather than through the api, because they
touch the migration path, the local filesystem or a local ONNX model.

</details>

## Technical depth

<img src="assets/readme/depth.svg" width="100%" alt="Under the hood: layers are enforced by import-linter; one strict settings schema rejects unknown keys; CI replays recorded meetings without secrets or network; a claim whose quote is missing from its source is never served; meeting claims never change what the owner approved; one record lock serializes forget, debrief and imports.">

- **Enforced layering.** Package layers and boundaries are contracts in
  [`pyproject.toml`](pyproject.toml) checked by `import-linter`; a package that imports
  one above it fails the build.
- **Strict configuration.** Every setting is one `FAKEYOU_*` schema in
  [`src/fakeyou/config/settings.py`](src/fakeyou/config/settings.py); an unknown key is
  an error, not a silent default.
- **Replayed meetings in CI.** The meeting simulator drives the whole worker against
  a fake Meet page. On every pull request it replays recorded provider cassettes with
  no secrets and no network ([docs/development.md](docs/development.md)).
- **Evidence or nothing.** When a debrief item's quote is missing from the transcript
  entry it cites, the decision register reports that debrief as invalid and serves
  none of its records ([`src/fakeyou/debrief/register.py`](src/fakeyou/debrief/register.py)).
- **Claims are not approvals.** Decision records are always `owner_approved: false`.
  The owner model, an append-only revision history in PostgreSQL, changes only through
  the owner's own writes or approved proposals.
- **Serialized persistence.** One record lock per meeting serializes forget, debrief,
  ingestion and lineage imports; curated lineage is replaced only with the current
  revision ([`src/fakeyou/debrief/lineage.py`](src/fakeyou/debrief/lineage.py)).
- **Offline evaluation before models.** Decision lineage classification was measured
  against a curated offline benchmark first; the full end-to-end pilot missed its
  pre-registered supersession-precision gate by one prediction (0.889 against 0.90).
  The owner chose to enable machine suggestions in the shipped example config
  anyway; a suggestion never takes effect until the owner reviews it, and the
  held-out gate remains unpassed
  ([pilot postmortem](docs/reports/2026-12-06-dm2b-pilot-5-postmortem.md)).

## Project direction

<img src="assets/readme/direction.svg" width="100%" alt="Where Fakeyou is going. Shipped: decision register and lineage, owner model approvals, calendar and web app, forget and retention. Evaluating: model-classified lineage, pilot run and gate not passed, held-out data needed. Ambition: decision intelligence, an engineering chief of staff, controlled participation.">

Fakeyou is growing from a meeting participant toward an engineering chief of staff: a
trustworthy history of what a team decided, by whom and on what evidence.

- **Shipped:** the decision register, curated decision lineage, the owner model with
  proposals that change nothing until approved, forget with retention sweeps,
  accounts with Google sign-in, calendar auto-join, the web app with live meeting
  status and streamed transcript, daily usage limits, join reliability reporting,
  and one Kubernetes Job per session that a replacement worker can resume.
- **Evaluating:** classifying relationships between decisions with a model. The
  classifier has been run end to end against the development benchmark and missed
  its pre-registered gate by one prediction. The shipped example config enables it
  by the owner's decision regardless; every suggestion stays pending until the
  owner reviews it, and the held-out gate remains unpassed.
- **Ambition, not commitment:** decision intelligence across meetings, an engineering
  chief of staff, and clear boundaries for when the twin may speak for its owner.

Known limits: Google Meet only; Teams and Zoom are not implemented. A Meet
server-side overload ends the session instead of reconnecting indefinitely. Live
latency targets are kept in
[`src/fakeyou/session_targets.json`](src/fakeyou/session_targets.json) (first audio
p50 at most 3.5 s, p95 at most 6.5 s); they are targets, not measured guarantees.

## Contributing

<img src="assets/readme/outro.svg" width="100%" alt="Build it with us. Issues, ideas and focused pull requests welcome.">

Issues and pull requests are welcome. Please open an issue before a larger change.

1. Use the issue templates for bug reports, feature requests, live session reports
   and decisions or parked backlog; each asks for the evidence behind its claims.
2. Keep each pull request focused and fill in
   [the pull request template](.github/pull_request_template.md).
3. Run the gates before asking for review:

```sh
uv run --no-sync pytest
uv run --no-sync mypy
uv run --no-sync ruff check . && uv run --no-sync ruff format --check .
uv run --no-sync lint-imports
uv run --no-sync deptry .
```

Further reading: [configuration](docs/configuration.md), [API behaviour](docs/api.md),
[development and the meeting simulator](docs/development.md), and
[maintaining the README artwork](docs/readme/README.md).

## License

Fakeyou is licensed under the Apache License 2.0.
