# Changelog

All notable changes to this SDK. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [semver](https://semver.org/) (see STABILITY.md).

## [Unreleased]

### Removed

- **Breaking:** flags and experiments: `flag`, `flag_value`, `flag_decision`, `refresh_flags`, `close`, `evaluate_flag`, the `bivrotha.flags` module and the `flags_ttl` and `flags_mode` options.

### Migration

- Feature flags and experiments are no longer part of Bivrotha; use a flag service such as Lucida or any OpenFeature provider. Customers keep sending `$exposure` through `track` if they want it in Bivrotha.

## [0.5.0] - 2026-12-22

The deprecation-notice period and the release-candidate week were waived for this pre-1.0 release; see Migration.

### Added

- `bivrotha.identifiers`: `normalize_email`, `normalize_phone`, `hash_identifier`, `scrub_pii`; `bivrotha.context`: `with_subject(client, subject)` and `from_context()` (contextvars).
- Management methods for the rest of the ops the shared conformance file names: region moves (`region_moves_plan`, `region_moves_cancel`), sandbox seed and clear, network agreement and reports, market licenses, ledger and statements, billing profile, portal, plan change, estimate and usage export, org get and update, `properties_promote`, interest settings and aspect coverage. `environment` (`dev` or `staging`) now also picks the data space of management calls, sent as `?environment=` (OP-12).
- `bivrotha.envelopes.send_envelopes(ingest_url, secret, envelopes)` (IN-41, IN-P22): sends 1 to `MAX_ENVELOPE_BATCH` (100) signed envelopes to a connector source, signed like a webhook, and returns one result per envelope in order; a single envelope the consent lane did not keep has `lane: "anonymous"`.
- `units(amount, unit)` (EV-54, F-P21): the `{"amount", "unit"}` value of a schema field of type units (points, credits, tokens), beside `money()`; the unit is upper-cased and the amount is a decimal string the edge rounds to the unit's registered decimals.
- Flag rules: the `known` and `unknown` condition operators (MK-20) match like `exists` and `not_exists`; the shared vectors pin them.
- Exposure epoch (AJ-83): a flag's `epoch` (raised each time an experiment on it starts or resumes) is part of the exposure memory's key, so a new epoch sends each `$exposure` again.
- `SizeEntry` (a `TypedDict`) and `set_sizes(subject, sizes)` write the `sizes` preference (PF-72, PF-P40): an entry per garment domain and sizing system; keys you do not set are not sent.
- `catalog_changes(catalog, kind, after, limit)` (`GET /v1/catalogs/changes`), `catalog_import(url, **options)`, `catalog_delete(ids, reason=)` and `effects=` on `catalog_upsert` (`profile_only` or `none` for a history load; `all` sends nothing); `reason="sold"` logs a delete as a sale (MK-44).
- Every management operation of the shared conformance file as a client method (about 100: `dsr_*`, `rights_*`, `limits_*`, `log_drains_*`, `properties_*`, `property_groups_*`, `operator_access_*`, `connectors_*`, `interests_*`, `requests_*`, `members_*`, `recommend_bulk_*`, `profiles_export`, `profiles_at`, ...), generated from `sdk/go/gen/mgmt_ops.json`; `recommend_bulk_download`, `install_vocabulary(pack=)`, `aspects.list(type=, origin=)`, `aspects.get(types=, min_weight=)`, `lookalike_score(explain=)`.
- `QuotaExceeded` (a `BivrothaError`): a 429 `quota_exceeded` is never retried, even by an older server, and exposes `meter`, `scope`, `limit`, `used`, `resets_at`, `upgrade_url` (OP-45).
- `list_group_proposals(kind, status, limit, cursor)` and `decide_group_proposal(id, action, group_id, actor)`: `GET /v1/groups/proposals`, `POST /v1/groups/proposals/{id}` (EV-90).
- `RecommendFilters` (a `TypedDict` for `recommend(filters=...)`): attributes as a value, an any-of list or a range, `excludeAttributes`, `excludeOwners`, `excludeBrands`, `excludeCategories`, `createdSince`, `hasImage`.
- `hide_owner`, `follow` and `unfollow`: the stated lists `hidden_owners`, `followed_owners`, `followed_brands` and `followed_categories`; `recommend(strategy="from_followed")` ranks the owners a person follows.
- `event_id_from(namespace, *parts)`: deterministic UUIDv5 event ids (EV-18); same ids in every SDK.
- `alias_batch(pairs, dry_run=False)`: `POST /v1/alias/batch`, 1000 pairs per request, per-pair status, `observedAt`; needs personalization consent like `alias`.
- `batch(events, defaults=None, atomic=False)`: fields shared by the batch are sent once in `defaults` (EV-20); `atomic` sends `?atomic=1`.
- `batch` returns a `BatchResult` (still an int, the number sent) with `replayed`, `payload_mismatches`, `receipt` and `events` (a duplicate carries `payloadMatches`, `duplicateOf`, `firstReceivedAt`).
- W3C trace context (DX-107): `track(..., traceparent=)`, a per-item `traceparent` in `batch`, `for_request(header)` for a request's header, and `valid_traceparent()`. An invalid value is not sent.
- `bv.jobs` (`list`, `get`, `cancel`, `wait`): management jobs; `wait` raises `job_wait_timeout`.
- `consent_get(subject)`: stored consent of the person the subject belongs to.
- `get_tombstone` and `lift_tombstone` (with a reason).
- `BivrothaError.retry_after` (seconds): a 429 `erase_rate_limited` is raised at once, not retried.

### Changed

- Warns once when the `api_key` does not start with `bvk_` (`expected a bvk_ secret key`). The key is never printed.

### Fixed

- `alias` checks personalization consent by default (it checked analytics), as the other server SDKs do.
- A subject with only an `accountId` is sent as `{accountId}`; no event id stands in for an anonymous id.

### Migration

- A new one-time warning appears if the API key does not start with `bvk_`; use a secret key to silence it.

## [0.4.2] - 2026-12-19

### Added

- `org` option (default `BIVROTHA_ORG`), sent as `?orgId` on management calls (aspects, paginate,
  billing, install_vocabulary, events, refunds, catalogs), and `org=` on each of those methods to
  override it per call. Tokens that reach several orgs need it.

## [0.4.1] - 2026-12-19

### Fixed

- Requests send `User-Agent: bivrotha-python/<version>`; Cloudflare refused the default
  `Python-urllib` agent with 403 (error 1010) on app.bivrotha.com.

## [0.4.0] - 2026-12-18

### Added

- Aspects: `bv.aspects.list/all/get/domains/set_override/clear_override` (`/api/v1/aspects`).
- `paginate(path, query)`: a generator over every item of any management list, following
  `nextCursor` lazily and keeping the sort.
- `billing()` (with `devLookups {used, limit}`) and `install_vocabulary(version="v1", merge=False)`.
- Typed errors, subclasses of `BivrothaError`: `PlanUpgradeRequired` (402, `required_plan`,
  `feature`) and `InvalidCursor` (`code == "invalid_cursor"`). A 403 keeps its code
  (`server_only`, `forbidden`), lookalike calls included.
- `recommend` documents `candidates` with attributes and the response's `removed`.
- Lookalikes: `lookalike(context, options)` (`POST /v1/lookalike`) and `lookalikeScore(seed)`
  (`POST /v1/lookalike/score`). Answers are aggregates over at least 50 neighbours; see
  docs/lookalikes.md. Scoring a known user (`accountId`/`userId`) needs a server secret key.

## [0.3.0] - 2026-12-18

### Added

- `Bivrotha()` reads `BIVROTHA_EDGE_URL`, `BIVROTHA_API_KEY` and `BIVROTHA_PROPERTY_ID` when
  unset (`NET_*` still work); `env_default(name)` exposes the shared variables.
- `profile` (include, keys, explain), `alias` (merge result), `event_fate` and `recent_events`.
- `features` sends `keys=` (globs such as `interest.*` work); the edge still reads `names=`.
- Flags stay current through `GET /v1/flags/stream` (`flags_mode="stream"`, the default; `close()` stops it); `"poll"` re-reads with the ETag. `revoke()`, and an offline outbox (`offline_dir`, `flush_offline()`).
- `BivrothaError` parses the API error shape: `code`, `message`, `fields`, `request_id`, `docs`, `retryable`.
- Flags ruleset v2 evaluated in-process: `flag`, `flag_value`, `flag_decision`, `refresh_flags` and `bivrotha.flags.evaluate` (typed values, ordered rules, environments, schedules, sticky bucketing by account id, one `$exposure` per subject). Pinned to the engine by `sdk/flags-v2-vectors.json`.
- README documents every method, its edge route, retries and errors; links to the SDK support matrix and stability promise.
- Release workflow publishes to the registry when enabled (see the monorepo `docs/runbooks/sdk-releasing.md`).

### Fixed

- Client credentials are exchanged at `token_url` (default `https://app.bivrotha.com/api/oauth/token`); the edge has no token route.

## [0.1.0]

First release.
