# Didit server SDKs: shared design contract

This document is identical in every Didit server SDK repository: `sdk-python`, `sdk-node`, `sdk-go`, `sdk-java`, `sdk-php`, `sdk-ruby` and `sdk-dotnet`.
It is the contract that keeps the seven SDKs consistent.
A change to it is made in all seven repositories, in the same words.
Where this document and an SDK disagree, the SDK is wrong.

Version 4, 2026-12-03.

## 1. Goal

A backend developer integrates Didit in minutes, in their own language, with an SDK that feels native to that language.
The SDK covers the whole public server-side API, with real types for every request and response, and it stays current as the API changes.
Quality bar: the official Stripe, OpenAI and Twilio libraries.
The SDKs are thin, predictable and boring: no hidden magic, no framework lock-in, minimal dependencies.

## 2. Repositories and packages

| Language | Repository | Package | Import / namespace | Minimum runtime |
|---|---|---|---|---|
| Python | `didit-protocol/sdk-python` | PyPI `didit-sdk` (see 2.1) | `import didit` | Python 3.10 |
| TypeScript / JavaScript | `didit-protocol/sdk-node` | npm `@didit-protocol/sdk-node` | `import Didit from "@didit-protocol/sdk-node"` | Node 18 (also Bun, Deno, edge runtimes with `fetch`) |
| Go | `didit-protocol/sdk-go` | module `github.com/didit-protocol/sdk-go` | `package didit` | Go 1.22 |
| Java / Kotlin | `didit-protocol/sdk-java` | Maven `me.didit:didit-java` | `me.didit` | Java 11 |
| PHP | `didit-protocol/sdk-php` | Packagist `didit-protocol/sdk-php` | `Didit\` | PHP 8.1 |
| Ruby | `didit-protocol/sdk-ruby` | RubyGems `didit-sdk` (the name `didit` is taken) | `require "didit"`, module `Didit` | Ruby 3.1 |
| C# / .NET | `didit-protocol/sdk-dotnet` | NuGet `Didit` | `namespace Didit` | .NET 8 and .NET Standard 2.0 |

The repository names follow the existing client SDKs (`sdk-web`, `sdk-ios`, `sdk-android`, `sdk-flutter`, `sdk-react-native`).
The Maven group `me.didit` is the one `sdk-android` already publishes under.

### 2.1 Python package name

PyPI `didit` belongs to an unrelated project from 2013.
PyPI `didit-sdk` is a community package by Agustin Saiz (MIT, unofficial, sessions only).
He transferred the `didit-sdk` project to Didit, and the official SDK published 1.0.0 under that name on 2026-10-29.
As agreed with him, his releases 0.1.0 to 0.4.0 stay published, his PyPI user stays on the project, and the 1.0.0 release notes credit the initial community versions.

## 3. Source of truth: the OpenAPI contract

Every SDK is generated from Didit's published OpenAPI documents and checked against them in CI.

| File in `openapi/` | Upstream | Base URL |
|---|---|---|
| `verification.json` | `https://docs.didit.me/openapi-25.json` (mintlify-docs `openapi-25.json`, branch `main`) | `https://verification.didit.me` |
| `account.json` | `https://docs.didit.me/openapi-auth.json` (mintlify-docs `openapi-auth.json`) | `https://apx.didit.me/auth/v2` |
| `authentication.json` | `https://docs.didit.me/openapi-authentication.json` (mintlify-docs `openapi-authentication.json`) | the application's issuer (section 10) |
| `overlay.json` | this repository | - |
| `webhook-vectors.json` | generated from `service-didit-verification/src/sessions/utils/webhooks.py` | - |
| `SOURCE.json` | URL, SHA-256 and fetch time of each upstream file | - |

The upstream files are copied byte for byte and never edited by hand.
`overlay.json` holds the SDK naming (section 4) for operations whose upstream definition does not carry it yet.
When an operation carries `x-didit-sdk` upstream, the upstream value wins and the overlay entry is deleted.
`authentication.json` describes the Authentication runtime (section 10). The `authentication` module stays hand-written, because token verification needs code a generator cannot produce; a contract test (section 11) keeps it aligned with the document.

### 3.1 Spec sync

Every repository has `.github/workflows/spec-sync.yml`, run daily and on `workflow_dispatch`.
mintlify-docs starts it in all seven repositories through `workflow_dispatch` as soon as docs.didit.me serves a changed OpenAPI document (`server-sdk-spec-sync.yml` there); mintlify-docs `main` documents only what production serves, so no SDK gets an operation or field before the API serves it.
It downloads the upstream files, and when any of them changed it regenerates the code, runs the full test suite and opens a pull request titled `<type>(spec): sync API spec YYYY-MM-DD`.
The type follows section 13 and is the same in every repository: `feat(spec)` when the sync adds or changes anything a caller can observe (an operation, parameter, field, enum value or response shape), a minor release; `chore(spec)` when only descriptions, examples or other documentation changed, which releases nothing on its own.
The commit never carries `!` or a `BREAKING CHANGE:` footer: a change that mirrors the API is never a major version (section 13).
The pull request body opens with a "Breaking changes" section, then lists added, removed and changed operations and schemas.
"Breaking changes" lists every change that can break typed code, or says "None detected": a field or parameter whose type changed, a field that can now be null, a removed operation, field or enum value, and a newly required parameter or request field.
Every repository detects exactly that list, so the seven pull requests for one upstream change report the same breaking changes.
The rules, checked in every repository by the shared vectors in `openapi/breaking-vectors.json` (generated in sdk-python and copied byte for byte into the other six; a rule change lands there first):

- Responses (the body of every 2xx status): a removed field, a field whose type changed, a field that can now be null or is no longer required, and a removed enum value count. A typed string format (`date`, `date-time`, `binary`) gained, lost or changed, and a typed value becoming untyped or the reverse, are type changes. An added field or enum value is listed, not counted: enums are open and unknown values must be accepted.
- Requests (path, query and header parameters, and the body): a removed parameter or field, a parameter or field whose type changed, a new required parameter or field, an optional one becoming required, a body becoming required, and a removed enum value count. A parameter or field that can now be null or stops being required is listed, not counted, because it only widens what a caller may send.
- Operations: a removed operation counts when its SDK method goes; a moved operation's changes count under its new path; an added operation is listed. Operations with `server: false` are listed and never counted.
- Unions (`oneOf`, `anyOf`): each old variant is paired with the variant it became, and changes inside a paired variant follow the rules above even when other variants are added, removed or reordered. A renamed variant title is listed, not counted.
- Success statuses: a method returns every 2xx body. An added 2xx status without a body counts as "can now be null"; a removed status whose body no other 2xx status returns counts as a type change; any other status change is listed.
- Every counted change reaches the release notes, with no cap.
The release notes repeat that list under "API changes that can break typed code".
A new server operation without SDK naming fails the generator with a message that names the operation; the fix is an entry in `overlay.json` (or upstream).
The sync never deletes a public SDK method silently: a removed operation is marked deprecated for one minor version first, and the pull request says so.

## 4. Naming layer: `x-didit-sdk`

Every operation has an `x-didit-sdk` object:

```json
{"resource": "sessions.imports", "method": "create", "auth": "api_key", "server": true, "scope": "application"}
```

- `resource`: dot path of snake_case resource names; each segment becomes a nested resource accessor.
- `method`: snake_case method name on that resource.
- `auth`: `api_key` (header `x-api-key`), `account_token` (Bearer from `account.login`), `none`, `device_token` or `public`.
- `server`: `false` for operations that use an end-user or device token (`Session-Token`, `X-Transaction-Token`, case-request tokens, Travel Rule pickup and widget links). Server SDKs do not expose them.
- `scope: "application"`: the path starts with `/v3/organization/{organization_id}/application/{application_id}/`. The SDK fills both ids from the client options, so methods never take them as arguments. Calling such a method without both options raises a configuration error before any request is sent.

Convert names to the language's idiom and nothing else:

| Language | Example: `sessions.imports.create` |
|---|---|
| Python | `client.sessions.imports.create(...)` and `await client.sessions.imports.create(...)` on `AsyncDidit` |
| TypeScript | `await didit.sessions.imports.create({...})` |
| Go | `client.Sessions.Imports.Create(ctx, params)` |
| Java | `client.sessions().imports().create(params)` plus `createAsync` returning `CompletableFuture` |
| PHP | `$didit->sessions->imports->create([...])` |
| Ruby | `didit.sessions.imports.create(...)` |
| C# | `await client.Sessions.Imports.CreateAsync(...)` |

The full resource tree is generated from `openapi/*.json`: the upstream `x-didit-sdk` naming plus the `overlay.json` entries upstream does not carry yet.
Highlights: `sessions`, `sessions.imports`, `sessions.reviews`, the standalone APIs (`id_verification.verify`, `face_match.compare`, `face_search.search`, `passive_liveness.check`, `age_estimation.estimate`, `proof_of_address.verify`, `document_ai.analyze`, `aml.screen`, `database_validation.validate`, `phone.send_code`, `email.check_code`, `ip.assess_risk`, `kyb.search`), `id_wallets`, `fraud_checks`, `users`, `businesses`, `transactions`, `transactions.rules`, `transactions.travel_rule`, `wallet_screening`, `travel_rule`, `travel_rule.wallet_addresses`, `workflows`, `questionnaires`, `webhooks.destinations`, `billing`, `biometric_templates`, `customization`, `cases` (with `notes`, `links`, `checklist`, `requests`, `teams`, `routing_rules`, `blueprints`, `regulatory_reports`), `regulatory_reports`, `report_templates`, `networks`, and `account` (`account.organizations`, `account.applications`).

## 5. Architecture

Two layers, kept strictly apart.

**Generated layer** (`resources/` and `types/` or the language equivalent): one class or module per resource, one method per operation, one type per request and response schema.
Every generated file starts with `Code generated by codegen from openapi/*.json. DO NOT EDIT.`
CI regenerates and fails when the result differs from what is committed.
The generator lives in the repository (`codegen/`), is written in the SDK's own language or in Python, and reads only `openapi/`.

**Core layer** (hand-written, small, fully tested): configuration, HTTP transport, authentication headers, retries, timeouts, errors, pagination, multipart and binary bodies, webhook verification (section 9) and the Authentication helpers (section 10).

### 5.1 Type naming

- A `$ref` component keeps its component name in the language's case (`SessionDecision`).
- An inline request body becomes `<Resource><Method>Params` (`SessionsImportsCreateParams`); an inline response becomes `<Resource><Method>Response`.
- Inline nested objects take their parent's name plus the property name (`SessionsCreateParamsContactDetails`).
- Enums are open: unknown values from the API must never raise. Python uses `Literal[...] | str`; TypeScript a string union plus `(string & {})`; Go, Java and C# a string-backed type with constants for the known values; PHP string constants; Ruby frozen string constants.
- Unknown response fields are preserved and readable (forward compatibility), never dropped and never an error.
- Distinguish absent from `null` where the language allows it (Python `NotGiven`, TypeScript optional versus `| null`, Go `Opt[T]`, Java `Optional`/`JsonNullable`, C# `Optional<T>`).
- Date-time strings are exposed as the language's date-time type; money and score fields keep the spec's type (string decimals stay strings).

## 6. The client

```text
Didit(api_key, base_url?, organization_id?, application_id?, timeout = 60s, max_retries = 2, default_headers?, http_client?)
```

- `api_key` falls back to the `DIDIT_API_KEY` environment variable; `organization_id` and `application_id` to `DIDIT_ORGANIZATION_ID` and `DIDIT_APPLICATION_ID`.
- `base_url` defaults to `https://verification.didit.me`; `account_base_url` to `https://apx.didit.me/auth/v2`.
- Every option can be overridden per request (`with_options(...)` or a request options argument).
- `idempotency_key` exists only per request, never on the client constructor: it sends the `Idempotency-Key` header on that request. It is sent on `POST`, `PUT`, `PATCH` and `DELETE` only, never on another method. A client-wide default header of that name is ignored. It must be 1 to 255 printable ASCII characters (space to `~`) that neither start nor end with a space, because it travels as an HTTP header value that the server trims; anything else raises `ConfigurationError` before a request is sent. The SDK never invents a key: the caller chooses one per operation and passes the same key when it repeats that operation. On an operation whose contract declares the header as its own parameter, the option and the parameter set the same header and the option wins.
- Headers on every request: `x-api-key`, `User-Agent: didit-<language>/<version> (<runtime> <version>; <os>)`, `X-Didit-Client: <language>/<version>`, `Accept: application/json`.
- The API key is never logged, never included in an error message and never sent to any origin other than `base_url`, except to `account_base_url` for an `account.json` operation whose `auth` is `api_key` (the `authentication_setup` resource, section 10). A pagination `next` URL on another origin is refused.
- Optional debug logging (`DIDIT_LOG=debug`) prints method, path, status, duration and request id, never bodies or headers.
- Thread-safe and reusable: one client per process is the documented pattern.

## 7. Errors, retries and timeouts

| Error | When |
|---|---|
| `DiditError` | base of everything below |
| `APIConnectionError` / `APITimeoutError` | no response |
| `APIStatusError` | any non-2xx, with `status`, `body` (parsed JSON when possible), `headers`, `request_id` |
| `BadRequestError` 400, `AuthenticationError` 401, `PermissionDeniedError` 403, `NotFoundError` 404, `ConflictError` 409, `UnprocessableEntityError` 422, `RateLimitError` 429, `InternalServerError` 5xx | subclasses of `APIStatusError` |
| `WebhookVerificationError` | section 9, with a machine-readable `reason` |
| `ConfigurationError` | missing API key, missing organization or application id |

Retries: up to `max_retries` (default 2), exponential backoff starting at 0.5 s with full jitter, capped at 8 s, honouring `Retry-After` (seconds or HTTP date, capped at 60 s).
Retry on connection errors, timeouts, 408, 429 and 5xx for `GET`, `HEAD`, `PUT` and `DELETE`.
Never retry `POST` or `PATCH` after the request may have reached the server (a 5xx or a read timeout); retry them only on a connection that failed before sending, or on 429.
A `POST` or `PATCH` that carries an `Idempotency-Key` header is safe to repeat, so it follows the `GET` rule, sending the same key on every attempt.
With a key, a 409 whose `code` is `idempotency_key_in_progress` is retried too, honouring `Retry-After`; every other 409, `idempotency_key_reused` included, is raised as `ConflictError` at once.
Every response exposes the raw HTTP response (status, headers, request id) through the language's usual pattern (`with_raw_response`, `.asResponse()`, a `Response` field).

## 8. Lists, files and binary responses

- Lists use `limit` and `offset` and return `{count, next, previous, results}`. The SDK returns a page object with those fields plus auto-pagination: Python `for x in client.sessions.list(...)` and `async for`, TypeScript `for await`, Go an iterator (`iter.Seq2`), Java `Iterable` and `autoPager()`, PHP and Ruby `each`/`auto_paging_each`, C# `IAsyncEnumerable`.
- Multipart operations (standalone APIs with images, document uploads, face uploads) accept a path, bytes or a stream, with an optional file name and content type.
- Binary responses (PDF reports, network reports, wallet screening PDFs) return bytes or a stream, never parsed JSON.

## 9. Webhooks

`webhooks.verify(raw_body, headers, secret, tolerance = 300, allow_simple = false)` returns the typed event or raises `WebhookVerificationError`.
`secret` may be one secret or a list (rotation).
A second entry point, `webhooks.verify_parsed(payload, headers, secret)`, exists for frameworks that only expose the parsed JSON body; it can check `X-Signature-V2` only.
Alert webhooks have their own verifier, `webhooks.verify_alert` (9.5).
Ship the verifier in the core with no framework dependency; framework examples (FastAPI, Django, Flask, Express, Next.js, Gin, Spring Boot, Laravel, Symfony, Rails, ASP.NET Core) live in `examples/`, not in the package.

### 9.1 What Didit sends

From `build_webhook_signature_headers` in `service-didit-verification/src/sessions/utils/webhooks.py`:

- The body is `json.dumps(shorten_floats(payload), sort_keys=True, separators=(",", ":"))` in UTF-8, with Python's default `ensure_ascii=True` (non-ASCII as `\uXXXX`).
- `X-Signature`: lowercase hex HMAC-SHA256 of the exact body bytes.
- `X-Signature-V2`: lowercase hex HMAC-SHA256 of the canonical JSON (9.2). Recommended, because it survives middleware that re-encodes the body.
- `X-Signature-Simple` (deprecated, envelope only): HMAC-SHA256 of `"{timestamp}:{session_id}:{status}:{webhook_type}"`, missing fields as empty strings.
- During a secret rotation the same three signatures made with the previous secret arrive as `X-Signature-Previous`, `X-Signature-V2-Previous` and `X-Signature-Simple-Previous`.
- `X-Timestamp`: unix seconds, equal to the body's `timestamp`.
- The HMAC key is the secret's UTF-8 bytes.

### 9.2 Canonical JSON (what `X-Signature-V2` signs)

Parse the body, then serialise it exactly like Python's `json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` after `shorten_floats`:

- Objects: keys sorted by Unicode code point (not UTF-16 code unit order), written as `{"k":v,...}` with no whitespace.
- Strings: escape `"` as `\"`, `\` as `\\`, and `\n`, `\r`, `\t`, `\b`, `\f` with their short escapes; every other character below U+0020 as `\u00XX` with lowercase hex; everything else literal UTF-8 (including `/`, U+007F, U+2028 and U+2029).
- Numbers: a float with an integral value is written as an integer (`87.0` becomes `87`, `1e16` becomes `10000000000000000`); integers in plain decimal; other floats in Python `repr` form, which is the shortest round-trip digits with scientific notation when the decimal exponent is below -4 or at least 16, written `1e-05`, `1e-07`, `1.5e-05` (sign always, at least two exponent digits).
- `true`, `false`, `null` as is.

Implementations must parse numbers losslessly where the language allows it (Go `json.Number`, Java `BigDecimal`, C# `JsonElement` raw text, Python and Ruby native), so integers above 2^53 survive.
In TypeScript, canonicalise from the raw body with a token-preserving parser, because `JSON.parse` loses precision on such integers.

### 9.3 Verification rules

1. Read the timestamp from the body's `timestamp` (an integer); if `X-Timestamp` is present it must be equal (`timestamp_mismatch`).
2. Reject when `|now - timestamp| > tolerance` (`timestamp_out_of_tolerance`).
3. For each secret, accept when `X-Signature` matches the HMAC of the raw body, or `X-Signature-V2` matches the HMAC of the canonical JSON, or their `-Previous` variants match.
4. `X-Signature-Simple` (and its `-Previous`) counts only with `allow_simple = true`; even then the result says the body is unauthenticated, and the docs tell the receiver to re-fetch the record from the API.
5. Compare in constant time, and only well-formed 64-character lowercase hex values.
6. No signature header at all is `missing_signature`; no match is `invalid_signature`; an empty secret is a `ConfigurationError`.

`openapi/webhook-vectors.json` holds vectors produced by running the backend's own signing functions.
Every SDK test suite runs every vector and asserts the expected outcome, and asserts its canonical JSON equals `canonical_v2` byte for byte.

### 9.4 Typed events

Parse the verified body into a discriminated union on `webhook_type`: `status.updated`, `data.updated`, `user.status.updated`, `user.data.updated`, `business.status.updated`, `business.data.updated`, `activity.created`, `transaction.created`, `transaction.status.updated`, `travel_rule.status.updated`, `wallet.alert.triggered`, `workflow.compliance_changed`, `kyb.registry_search.resolved`, `bank.link.completed`, `bank.link.cancelled`, `bank.link.expired`, `bank.link.failed`, `bank.connection.created`, `bank.connection.updated`, `bank.connection.consent_expiring`, `bank.connection.renewal_required`, `bank.connection.renewed`, `bank.connection.revoked`, `bank.connection.deleted`, `bank.connection.history_complete`, `bank.data.updated`, `bank.sync.completed`, `bank.sync.failed`, `bank.sync.recovered`, plus an `UnknownEvent` that keeps the raw payload for any other type.
Envelope fields on every event: `event_id`, `webhook_type`, `timestamp`, `created_at`, `application_id`, `environment` (`live` or `sandbox`).
Session events add `session_id`, `business_session_id`, `session_kind`, `status`, `workflow_id`, `workflow_version`, `vendor_data`, `metadata`, `decision`, `resubmit_info`; transaction events add `transaction_id`, `txn_id`, `status`, `score`, `severity`, `amount`, `currency`, `direction`, `action_required`; Travel Rule events add `transaction_id`, `txn_id`, `travel_rule_status`, `rail`, `direction`; `wallet.alert.triggered` adds `alert_id`, `alert_event`, `alert_status`, `alert_code`, `alert_title`, `risk_score`, `severity`, `sanctions_hit`, `triggered_at`, `screened_address_id`, `wallet_address`, `blockchain`, `dominant_risk_category`, `ongoing_monitoring`, `screening_source`, `transaction_id`, of which `triggered_at`, `dominant_risk_category` and `transaction_id` may be null; user and business events add `vendor_user_id` or `vendor_business_id`, `vendor_data`, `status`.
Where the spec has a schema for the payload (for example the session decision), reuse the generated type.
Section 16.3 lists the Bank events. The four `bank.link.*` events carry their fields under `data`. The other Bank events carry theirs next to the envelope fields.

### 9.5 Alert webhooks

Alert webhooks are the team alerts Didit sends to an Alert webhook destination (Organization settings > Team notifications). They are not verification webhooks: they have their own payload, signing secret and signature, and send no `X-Signature`, no `X-Signature-Simple` and no `-Previous` header. The contract is `AlertWebhookPayload` and the `alert.*` entries under `x-webhooks` in `openapi-25.json`, and the page `integration/alert-webhooks`.

`webhooks.verify_alert(raw_body, headers, secret, tolerance = 300)` returns the typed alert or raises `WebhookVerificationError`. It is independent of `webhooks.verify`: neither accepts the other's deliveries. `secret` is the destination's full signing secret, including its `whsec_` prefix; the HMAC key is its UTF-8 bytes. A list of secrets is accepted like in section 9, although Didit sends no signature made with a previous secret. There is no parsed-body variant, because the signature covers the exact body bytes.

The checks, in this order:

1. `X-Timestamp` must be present and unix seconds (ASCII digits only), otherwise `missing_timestamp`.
2. Reject when `|now - X-Timestamp| > tolerance` (`timestamp_out_of_tolerance`). Didit signs every attempt, including retries, with a fresh timestamp.
3. No non-empty `X-Signature-V2` is `missing_signature`.
4. `X-Signature-V2` must equal the lowercase hex HMAC-SHA256 of the bytes of `X-Timestamp`, a literal `.`, then the raw body bytes, compared in constant time; anything else is `invalid_signature`.
5. Only then parse the body. A body that is not UTF-8 JSON, not an object, or has no string `webhook_type` is `invalid_payload`.

An empty secret or an invalid tolerance is a `ConfigurationError`, as in section 9.3.

Parse the verified body into a discriminated union on `webhook_type`: `alert.verification.in_review`, `alert.business_verification.in_review`, `alert.transaction.held`, `alert.aml.monitoring_hit`, `alert.billing.low_balance`, `alert.billing.bank_connections_ending`, `alert.billing.autorefill_failed`, `alert.billing.backup_card_charged`, `alert.webhook.delivery_failing`, `alert.service.degraded`, `alert.service.recovered`, `alert.test`, plus an `UnknownAlert` that keeps the raw payload for any other type. Type names follow the schema names (`VerificationInReviewAlert`, ..., `TestAlert`).
Fields on every alert: `webhook_type`, `alert_id`, `created_at`, `severity` (`info`, `warning`, `critical`), `organization` (`id`, `name`), `title`, `subtitle`, `data` and `url`. `data` always has `event`, `label` and `value`; `alert.billing.autorefill_failed` adds `paused`; `alert.service.degraded` and `alert.service.recovered` add `service`, `status`, `incident_id`, `service_name`, `state`, `affected`, `country_name`, `started_at`, `resolved_at`, `duration_minutes`, `title` and `body`. Unknown fields and `data` keys are kept as sent, never rejected.
Tests run every published example through the verifier, and cover changed bytes, a wrong signature or secret, stale and future timestamps at and beyond the tolerance, the order of the checks, and unknown alert types and `data` keys.

## 10. Authentication (Didit customer authentication)

Didit Authentication gives each application its own OpenID Connect issuer for the application's end users: hosted sign-in pages, passwords, codes, magic links, passkeys, social and enterprise SSO, MFA, organizations, step-up verification and agent access.
Source: `service-didit-auth/src/authentication/` (README, `urls.py`, `runtime_urls.py`, `host_urls.py`) on `development`; docs in mintlify-docs `authentication/` and `quickstarts/`.
It is in early access and reaches production in the 2026-11-01 release.

The server SDKs ship an `authentication` module for the customer's backend.
It never takes the API key: it talks to the application's issuer (`https://<slug>.auth.didit.me` or the customer's own domain), whose discovery document is `/.well-known/openid-configuration`.

- `Authentication(issuer)` or `Authentication.from_publishable_key("pk_live_..." | "pk_test_...")` (the key carries the base64url issuer).
- Discovery and JWKS fetched lazily and cached, honouring `Cache-Control` (5 minutes today); an unknown `kid` triggers at most one refetch per minute.
- `verify_access_token(token, audience?)`: ES256 only (reject `none`, HS*, RS* and any other algorithm), header `typ` `at+jwt`, `iss` equal to the issuer, `aud` when given, `exp`, `nbf` and `iat` with 60 s leeway. Returns typed claims: `iss`, `aud`, `client_id`, `sub`, `sid`, `jti`, `iat`, `exp`, `vendor_data`, `amr`, `org` (`id`, `role`), `verified`, `act`.
- `verify_id_token(token, nonce, audience)`: same checks plus `nonce`; claims add `auth_time`, `email`, `email_verified`, `name`, `phone_number`.
- `create_pkce()` (S256 verifier and challenge), `create_state()` and `create_nonce()`.
- `exchange_code(code, code_verifier, redirect_uri)` and `refresh(refresh_token)` against `POST token/`; document that refreshes for one session must be serialised, because reusing a consumed refresh token revokes the session.
- `get_session(access_token)` (`GET session/`) for instant revocation checks, and `revoke_session(access_token)` (`DELETE session/`).
- `create_step_up(access_token, action, amount?, currency?, return_to?)` (`POST step-up/`) and `retrieve_step_up(access_token, id)`; document that the backend acts only on status `approved`.
- `submit_agent_consent(access_token, challenge, decision, assertion?, scopes?, organization_ids?, lifetime?)` (`POST agents/consent/`) approves or denies a pending agent request and returns either the approval (`code`, `redirect_uri`, `state`) or the denial (`status` `denied`), and `create_agent_approval_options(access_token, challenge)` (`POST agents/consent/passkey/`) returns the WebAuthn request options (`options`) for the approving person.
  The browser performs WebAuthn and the backend forwards the JSON-serialised assertion; the `challenge` is the pending agent request secret, so never log it, and neither method returns an access or refresh token.
- Secrets in errors: for `submit_agent_consent` and `create_agent_approval_options`, the secrets are the `challenge` and every string inside the `assertion` (object keys and values, at any depth) that is at least 16 characters long. Shorter strings (field names such as `id` or `type`, values such as `public-key`) are not secrets: every sensitive WebAuthn value is longer (Didit's issuer mints user handles from a 16-byte identity id, credential ids are at least 16 bytes, and the signature, authenticator data and client data are longer still), and matching short words would erase error codes such as `invalid_grant`.
  When either call fails, the error is built from the redacted response, never from its raw text:
  1. If the body parses as JSON, walk the parsed value and replace every string (object key or value) that contains a secret anywhere in it with `[redacted]` as a whole; strings are compared after JSON decoding, so escape spellings in the raw text do not matter, and a redacted key that collides with another key is numbered (`[redacted]`, `[redacted]2`, ...).
  2. If the body does not parse as JSON (including a body cut at the response size limit), the error's `body` is the string `[redacted]` and the raw text is not kept anywhere on the error.
  3. A successful response reaches the caller unchanged (the approval options carry the challenge by design). Every error of these calls, on any status (a malformed 2xx body included), is built only from a sanitized copy of the response (status text, header names and values, request id and body, by rules 1 and 2): the message, its detail, any length cap, the request id and any raw response the error exposes. A connection or timeout error, or a failure to serialize the request, carries a fixed message and no underlying exception text.
  Tests cover a secret that prefixes another, a secret inside a longer string, a short assertion field name (`id`) that does not erase an error code (`invalid_grant`), a secret used as an object key, a secret echoed with other JSON escapes (`\/`, uppercase `\u00E9`), a non-JSON body, and a body longer than the detail cap.
- Browser-only routes (hosted pages, password, email and phone codes, passkeys, MFA, social, SSO) are out of scope.
- Authentication setup (sign-in methods, settings, branding, domain, emails, native apps, onboarding, protection and verified fields) is a management API on `account_base_url` that accepts a named API key holding the `authentication` scope. It is generated from `account.json` as the `authentication_setup` resource (`auth: api_key`, `server: true`), with `organization_id` and `application_id` as arguments; it is not part of this hand-written module, which still never takes the API key.
- Authentication events do not exist as webhooks yet; do not invent `auth.*` webhook types.

Tests use a locally generated ES256 key pair and a stubbed issuer; never call a real issuer in unit tests.

## 11. Tests and quality gates

- Unit tests for the core: configuration, headers, errors per status, the idempotency key option, retry policy (including the no-retry cases for `POST` and the cases with an idempotency key), `Retry-After`, timeouts, pagination, multipart, binary responses, origin check, redaction.
- Generated tests: one test per server operation from the spec's examples, with a mocked HTTP layer, asserting method, path (ids filled, application scope expanded), query, body encoding and response parsing.
- Contract test: every `server: true` operation in `openapi/` has exactly one SDK method, and nothing else exists. For `authentication.json` the methods are the hand-written ones of section 10, so a spec sync that adds, removes or renames an Authentication operation fails until the module follows.
- Webhook vectors (9.3) and Authentication token tests (10).
- Optional live smoke tests against a sandbox application, run only when `DIDIT_SANDBOX_API_KEY` is set; never in default CI; they create nothing that costs money beyond sandbox sessions.
- Strict static checks: Python `mypy --strict` and `pyright`, ruff; TypeScript `strict` with no `any` in public types, eslint; Go `go vet`, `staticcheck`, `golangci-lint`; Java `-Werror` with errorprone and nullness annotations; PHP PHPStan level max and PHP-CS-Fixer; Ruby RBS signatures checked with Steep, RuboCop; C# nullable enabled with warnings as errors.
- CI matrix over every supported runtime version on Linux, plus macOS and Windows where the language is commonly used there.
- Coverage of the core at 90 % or more; the number is not a substitute for behaviour tests.

## 12. Dependencies

Minimal and mainstream.
Python: `httpx`, `pydantic>=2`, `typing-extensions`, and `cryptography` only for the Authentication module (optional extra `didit-sdk[auth]`).
TypeScript: no runtime dependencies (`fetch`, `crypto.subtle`).
Go: standard library only.
Java: `java.net.http` and Jackson.
PHP: PSR-18 and PSR-17 with discovery, Guzzle as the suggested default, `firebase/php-jwt` or an equivalent only for Authentication.
Ruby: `net/http` from the standard library, `jwt` only for Authentication.
.NET: `System.Net.Http`, `System.Text.Json`, `Microsoft.IdentityModel.Tokens` only for Authentication.

## 13. Versioning and release

- Semantic versioning with one rule for API changes (Alex, 2026-11-06): a change that mirrors the Didit API is a minor version, including one that breaks typed code (a type change, a field that can now be null, a removed field, operation or enum value). The API already behaves that way for every caller, so an older SDK version is not safer, and a major would keep users on it. The release notes list such changes under "API changes that can break typed code".
- A major version is only for a change to the SDK's own design: renaming or removing an SDK method or resource the API still has, changing client configuration, errors, retries, pagination or webhook verification behaviour, or dropping a supported runtime version. An API change never needs a new Go `/vN` module path.
- Each language keeps its own version number: Node, PHP and Ruby moved to 2.x on 2026-11-05 under the earlier rule and continue from there.
- Releases are cut by release-please from conventional commits; `CHANGELOG.md` is generated and never edited by hand.
- Release workflows publish with trusted publishing where the registry supports it (PyPI, npm with provenance, RubyGems and NuGet), Maven Central through the Central Portal with signed artifacts (token and signing key in the `maven-central` environment), Packagist through its GitHub hook, and Go module tags announced to proxy.golang.org.
- 1.0.0 shipped on 2026-10-29 with Alex's approval, and the repositories are public.
- Every release after that publishes straight from the repository, with no person in the loop for API changes (Alex, 2026-11-07). `.github/workflows/bot-pull-requests.yml` starts CI on the spec sync and release-please pull requests and turns on auto-merge with squash, so each merges once the required `CI passed` check passes. Merging the release pull request creates the vX.Y.Z tag and publishes, and the release workflow then waits until the registry serves the version, or fails.
- A pull request opened with `GITHUB_TOKEN` gets its `pull_request` CI run only after a maintainer approves it (the repositories are public), so that workflow starts `ci.yml` with `workflow_dispatch`. GitHub leaves the check runs of a manual run off the pull request, so that run's `report` job sets its result as the commit status `CI passed` on the head commit, which the pull request shows and the required check reads. A merge made by that auto-merge starts no push workflow, so the `report` job, and `bot-pull-requests.yml` every 30 minutes, start the release workflows on `main` when the newest commit has no run of them.
- A person decides, and the pull request gets the `needs-alex` label instead of auto-merge, when a spec sync failed a check, when a pull request asks for a major version (a release pull request for a new major version, or a sync commit with `!` or a `BREAKING CHANGE:` footer), or when it carries commits from people. The `do-not-merge` label, or turning auto-merge off by hand, keeps any of these pull requests from merging.
- A release created with `GITHUB_TOKEN` does not trigger other workflows, so a repository that publishes from a separate `release.yml` has release-please start it with `workflow_dispatch` for the new tag. No personal access token is stored.

## 14. Documentation and positioning

- README: one-line pitch ("The official Didit <language> library"), install, a quickstart (create a session, read the decision, verify a webhook), configuration, errors, pagination, webhooks, Authentication, links to docs.didit.me, supported runtimes, and versioning policy.
- `examples/`: runnable examples for the main flows (KYC session, standalone ID verification, AML screening, transaction screening, Travel Rule, Authentication token verification) and webhook receivers for the popular frameworks.
- Package metadata with description, keywords (identity verification, KYC, KYB, AML, liveness, transaction monitoring, Travel Rule, Didit), homepage `https://didit.me`, docs `https://docs.didit.me`, repository and license.
- docs.didit.me gets a Server SDKs section and per-operation code samples in every language (OpenAPI `x-codeSamples`), published together with the first release.
- License MIT (`Copyright (c) 2026 Didit`), like the client SDKs. `SECURITY.md` points to GitHub private vulnerability reporting and support@didit.me.

## 15. Keeping SDKs current (the rule)

Any change to a public API endpoint, parameter, request or response field, enum value, error, webhook payload or authentication flow in `service-didit-verification` or `service-didit-auth` must update the OpenAPI documents in mintlify-docs in the same change set.
The spec sync (3.1) then opens a pull request in every SDK repository; whoever changed the backend makes sure those pull requests merge, adding hand-written core changes (webhooks, Authentication) where the change needs them.
The rule lives in `CLAUDE.md` and `AGENTS.md` of the backends, of mintlify-docs, of every SDK repository, and of the Didit workspace.

## 16. Bank data and Bank Link

The `bank` resource exposes the Bank verification API: Bank Link, connections, accounts, balances, transactions, sync runs, institutions and coverage. It is generated from `openapi/verification.json` like every other resource; the hand-written `bank.*` webhook events are in section 9.4.

### 16.1 Operations

`client.bank` has `account_check` and the Bank data operations: `create_link`, `get_link`, `cancel_link`, `list_connections`, `get_connection`, `delete_connection`, `refresh_connection`, `list_sync_runs`, `get_sync_run`, `renew_connection`, `revoke_connection`, `list_accounts`, `get_account`, `get_balances`, `list_transactions`, `sync_transactions`, `list_institutions`, `get_institution` and `get_coverage`. The document is the contract: an operation the document does not have is not generated (the sandbox simulate and manage-link operations are not public yet).

- `delete_connection` stops access at the bank and deletes the stored accounts, balances and transactions; it cannot be undone. `revoke_connection` stops access; stored data stays readable until the retention window ends.
- Identifiers and tokens are opaque strings: never validate their format in the SDK.
- A deleted connection answers only `id`, `status`, `status_reason`, `created_at` and an `erasure` block.
- Bank data needs the `bank-data` permission on the API key and is not part of full access: a key without it answers `403` with `code: bank_data_access_denied`.
- In production the product is on for sandbox applications first; a live application's Bank data calls answer `404`.

### 16.2 Pagination, amounts and retries

Bank lists are cursor-paginated and are the exception to section 8: `list_connections`, `list_accounts`, `list_sync_runs` and `list_institutions` take `limit` and `cursor` and return `{items, next_cursor}`; pass `next_cursor` as `cursor` to read the next page. `list_transactions` takes `limit` and `page_token` and returns `{items, has_more, next_page_token}`; `sync_transactions` takes `cursor`, `limit` and `page_token` and returns changes with `has_more`, `next_cursor` and `next_page_token`. There is no auto-pagination for these lists: the cursor is opaque and the response is not the page envelope of section 8.
Amounts are decimal strings exactly as the API sends them, never floats. Every write takes an `Idempotency-Key` through the per-request option (section 6); a retry sends the same key.
A live sync beyond the bank's daily limit answers `429` with `code: refresh_limit_reached` and `Retry-After`; the error exposes the header like every other rate limit (section 7).

### 16.3 Webhook events

The typed `bank.*` events are part of the union in section 9.4. The four `bank.link.*` events carry `link_id`, `status`, `connection_id`, `connection_ids`, `renews_connection_id`, `check_id` and `error_code` under `data`. `connection_ids` lists every connection the link produced, first one first: one per bank on a link created with `allow_multiple_institutions`. It is optional: it is empty until the link completes, and absent on events stored before it existed. `renews_connection_id` is optional: it is absent on events stored before it existed, and null on a link that renews nothing. `bank.connection.updated` has two shapes: a revocation starting carries `connection_id`, `status` and `revocation_status`, every other update carries `connection_id`, `status`, `status_reason` and `ends_at`, so `revocation_status`, `status_reason` and `ends_at` are each optional. `bank.connection.revoked` may carry `status_reason` `unpaid` and `ended_by` `system`. Connection, data and sync events carry their fields next to the envelope fields: `connection_id`, `link_id`, `status`, `status_reason`, `initial_status`, `revocation_status`, `reason`, `ended_by`, `ended_at`, `retain_until`, `erasure_status`, `erased_at`, `consent_version`, `consent_expires_at`, `days_left`, `renew_by`, `renewable_until`, `accounts` (each account with `account_id`, `added`, `modified` and `removed`), `trigger`, `outcome`, `changed`, `balances_changed`, `error_code`, `failing_since` and `sync_id`. The envelope is the same as every other event.
