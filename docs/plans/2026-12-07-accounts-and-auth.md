# Accounts, Google sign-in and many twins

**Status: decided by the owner 2026-12-07, building.** The single-owner model goes:
no static owner or admin token, no configured owner or twin id. Every caller is
an account, every meeting belongs to an account's twin, and nothing of the old
path is left behind.

## Owner decisions

- Sign-in with Google (OIDC). The same Google consent later grants Calendar
  access for automatic joins.
- Open sign-up: any Google account may create an account, so limits are per
  account from the start.
- Admin is a flag on the account. `FAKEYOU_API__ADMIN_TOKEN` is removed.
- An account owns many twins. A session names its twin; the twin must belong
  to the caller.

## Data model (PostgreSQL, migration 0009)

| Table | Columns | Notes |
| --- | --- | --- |
| `accounts` | `account_id` (identifier, primary key), `google_subject` (unique), `email` (unique), `display_name`, `is_admin`, `created_at`, `last_login_at` | `account_id` is the `owner_id` every other table already uses |
| `twins` | `twin_id` (primary key), `account_id`, `display_name`, `created_at`, `retired_at` | twin ids stay globally unique identifiers |
| `api_tokens` | `token_id`, `account_id`, `name`, `token_sha256` (unique), `created_at`, `last_used_at`, `revoked_at` | personal tokens for the CLI and scripts; the secret is shown once |
| `web_sessions` | `session_sha256` (primary key), `account_id`, `created_at`, `expires_at`, `revoked_at` | browser sign-in; the cookie carries the secret, the table its hash |

`owner_id` columns in `meeting_sessions`, `owner_model_revisions` and the record
files keep their meaning: they now hold an `account_id`.

## Authentication

- One principal: `Principal(account_id, is_admin)`, resolved from a
  `Authorization: Bearer <personal token>` header or a `fakeyou_session` cookie.
  Both look up a SHA-256 in PostgreSQL; revoked or expired entries fail.
- Owner routes need an account; admin routes need `is_admin`. The rate limiter
  keys on the account.
- Removed settings: `FAKEYOU_API__OWNER_TOKEN`, `FAKEYOU_API__ADMIN_TOKEN`,
  `FAKEYOU_IDENTITY__OWNER_ID`, `FAKEYOU_IDENTITY__TWIN_ID`. Call sites that read
  them (API auth, chat, CLI client, local join, replay, persona loading) take the
  account and twin from the principal or from explicit arguments.
- New settings: `FAKEYOU_SIGN_IN__GOOGLE_CLIENT_ID`, `FAKEYOU_SIGN_IN__GOOGLE_CLIENT_SECRET`,
  `FAKEYOU_SIGN_IN__GOOGLE_REDIRECT_URL`, `FAKEYOU_SIGN_IN__WEB_ORIGIN`,
  `FAKEYOU_SIGN_IN__SESSION_DAYS`, `FAKEYOU_SIGN_IN__STATE_SECRET`,
  `FAKEYOU_SIGN_IN__OPEN_SIGN_UP`.

## Sign-in flow

`GET /v1/auth/google/start` redirects to Google with state, nonce and PKCE;
`GET /v1/auth/google/callback` exchanges the code and verifies the ID token
(signature, issuer, audience, expiry, nonce, `email_verified`). It finds the
account by Google subject, then by a one-time invite code carried from
`/start?invite=` (email must match), then by email only when Google manages that email
(`gmail.com`, or the token's `hd` equals the email domain); an admin account needs a
Google-managed email on every sign-in. Otherwise it creates
the account, its twin and the subject binding in one transaction while
`FAKEYOU_SIGN_IN__OPEN_SIGN_UP` is on. It records `last_login_at` and sets the
`__Host-fakeyou_session` cookie (HttpOnly, Secure, SameSite=Lax, Path=/).
`POST /v1/auth/logout` revokes the session when there is one and always clears the
cookie.

A request authenticated by the cookie on an unsafe method (POST, PUT, PATCH,
DELETE) must carry an `Origin` header matching the configured web origin, or it is
refused. SameSite=Lax alone does not stop a same-site attacker, and several
body-less POST routes (join, stop, resume, proposal approve/reject, item retire)
could otherwise be fired from a plain form. Bearer tokens are exempt.

## Accounts API

- `GET /v1/me`: the account and its twins.
- `GET/POST /v1/twins`, `DELETE /v1/twins/{twin_id}` (retire).
- `GET/POST /v1/tokens`, `DELETE /v1/tokens/{token_id}` (revoke).
- Admin: `GET /v1/admin/accounts`, `POST /v1/admin/accounts/{id}/admin`.
- Sessions, decisions and the owner model check that the named twin belongs to
  the caller; another account's twin answers 404.

## Bootstrap and the existing data

`fakeyou accounts create --email --account-id [--admin]` and
`fakeyou tokens create --account-id --name` write directly to PostgreSQL for the
first admin and for local development. An account created with an existing
`owner_id` (for example `hard_owner`) keeps that owner's records; its Google
identity binds on first sign-in with the same verified email.

## Limits for open sign-up

Per account: the existing request rate limit, at most a configured number of
concurrent meetings, and model spend capped per day (debrief, lineage and
answers). Failed authentications are limited per client address before the
database lookup, so open sign-up cannot flood PostgreSQL with bad tokens.
Numbers are settings.

## Order

1. Schema, repositories and the bootstrap CLI.
2. Principal from the database; the static tokens and configured ids removed and
   every call site migrated.
3. Google sign-in, session cookie, logout.
4. Twins and tokens API; twin ownership on every route.
5. Per-account limits.

Then automatic joins from Google Calendar and join reliability measurement.
