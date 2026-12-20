# Bivrotha Python SDK

Server-side Python client for sending consent-gated events to Bivrotha. Python 3.10+, standard
library only.

## Install

```sh
pip install bivrotha
```

## Usage

```python
import os
from bivrotha import Bivrotha, BivrothaError

bv = Bivrotha(
    "https://edge.bivrotha.com",
    api_key=os.environ["BIVROTHA_PROPERTY_SECRET"],
    property_id=os.environ["BIVROTHA_PROPERTY_ID"],   # property secret sent as X-Bivrotha-* headers
)
# or: Bivrotha(base_url, client_id=..., client_secret=...)  (OAuth client credentials)

bv.set_consent(["analytics"])          # fail-closed: nothing is sent before this
bv.track("purchase", {"total": 42}, subject={"accountId": "u_1"})
bv.identify(account_id="u_1", contact={"email": " A@B.com "})   # normalised; the edge tokenises
bv.batch([{"event": "view"}, {"event": "ad_click", "purpose": "advertising"}])  # -> 1 (advertising not granted)
```

| Method                                                                                                 | Route                                 | Notes                                                                                                                                                                                                                |
| ------------------------------------------------------------------------------------------------------ | ------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `set_consent(purposes)`                                                                                | –                                     | replaces the granted set; unset = everything dropped                                                                                                                                                                 |
| `track(event, props=None, subject=None, purpose="analytics") -> bool`                                  | `POST /v1/events`                     | `False` when the purpose is not granted                                                                                                                                                                              |
| `batch(events, defaults=None, atomic=False) -> BatchResult`                                            | `POST /v1/batch`                      | items: `event`, `props?`, `subject?`, `purpose?`; returns how many were sent (an int) with `.replayed`, `.payload_mismatches`, `.events`; `defaults` = fields shared by the batch (EV-20); `atomic` = all or nothing |
| `identify(account_id=None, anonymous_id=None, contact=None, traits=None, purpose="analytics") -> bool` | `POST /v1/identify`                   | contact: `email`, `phone`                                                                                                                                                                                            |
| `features(subject, patterns, purpose)`                                                                 | `GET /v1/profiles/{subject}/features` |                                                                                                                                                                                                                      |
| `flag(key, subject, segments=None, traits=None, fallback="control") -> str`                            | `GET /v1/flags` (cached)              | local evaluation of flags ruleset v2; needs `personalization`                                                                                                                                                        |
| `flag_value(key, subject, fallback, ...)`                                                              | –                                     | typed value; `fallback` on another type or unknown flag                                                                                                                                                              |
| `flag_decision(key, subject, ...) -> dict`                                                             | –                                     | `variant`, `value`, `exposure`, `reason`                                                                                                                                                                             |
| `refresh_flags()`                                                                                      | `GET /v1/flags`                       | re-read now (ETag); `flags_mode="stream"` (default) applies `GET /v1/flags/stream` changes within seconds, `"poll"` re-reads every `flags_ttl` s; `close()` stops the stream                                         |
| `revoke(subject, purposes=None, erase=False)`                                                          | `POST /v1/consent/revoke`             | withdraws purposes (all when `None`)                                                                                                                                                                                 |
| `consent_get(subject)`                                                                                 | `GET /v1/consent/{subject}`           | stored consent of the person (all linked ids): `purposes`, `denied`, `answers`, `receipts`                                                                                                                           |
| `flush_offline()`                                                                                      | –                                     | with `offline_dir`, transiently failed sends wait in an outbox and replay in order                                                                                                                                   |
| `recommend(slot=None, catalog=None, subject=None, limit=None, purpose=None, **body)`                   | `POST /v1/recommend`                  | extra keywords (strategy, itemId, candidateIds, filters, rules...) are sent as-is                                                                                                                                    |

```python
from bivrotha import event_id_from
bv.track("order_placed", {"total": 42}, {"accountId": "u_1"}, traceparent="00-<trace>-<span>-01")  # valid W3C values only
bv.for_request(request.headers.get("traceparent")).track("view")   # the request's trace on every event
bv.batch(events, defaults={"consentRef": "cr_1"})                  # shared fields sent once
bv.alias_batch([{"anonymousId": "s-1", "accountId": "u-1"}], dry_run=True)  # needs personalization consent
event_id_from("orders", "shop-1", "o-1")                           # same fact, same id, in every SDK
```

Errors: 429 and 5xx are retried (`max_retries`, default 3, jittered backoff) with the same
idempotency key; other failures raise `BivrothaError` with `.status`, `.code`,
`.message`, `.fields`, `.request_id`, `.docs`, `.retry_after` (seconds, from Retry-After) and `.retryable` (a 429 `erase_rate_limited` is raised at once) (the API error shape). Event ids are UUIDv7 and every
event carries its purpose, as the edge requires.

Typed subclasses: `PlanUpgradeRequired` (402; `.required_plan`, `.feature`), `QuotaExceeded` (429 quota_exceeded, never retried; `.meter`, `.scope`, `.limit`, `.used`, `.resets_at`, `.upgrade_url`) and `InvalidCursor`
(`.code == "invalid_cursor"`). A 403 keeps the server's code, e.g. `server_only` when a public key
asks a lookalike about a known user.

## Management API

Calls `/api/v1` on the host your `token_url` points at.

```python
page = bv.aspects.list(search="age", domain="demographics", limit=50)   # {items, total, nextCursor}
for a in bv.aspects.all(domain="demographics"):                         # pages lazily
    print(a["key"])
bv.aspects.get("demographics.age_band", depth=2)                        # + relations, graph
bv.aspects.domains()
bv.aspects.set_override("demographics.age_band", {"label": "Age group"})
bv.aspects.clear_override("demographics.age_band")

for aud in bv.paginate("/audiences", {"sort": "-createdAt"}):          # any management list
    ...
bv.billing()["devLookups"]                                              # {used, limit}
bv.install_vocabulary("v1", merge=True)
job = bv.jobs.wait(job_id)                                              # also jobs.list / get / cancel
```

Every other management operation is a client method named for the Node call in snake case, for example
`bv.dsr_export_link(id, {"format": "ndjson"})`, `bv.log_drains_create({...})`, `bv.operator_access_approve(id)`,
`bv.limits_get({"orgId": org})`. Path ids are arguments; `params` carries the query fields or the JSON body (a list is
comma-joined in a query) and the result is the decoded JSON. `aspects_all_changes` and `profiles_export` are
generators over every page; `recommend_bulk_download(id)` returns the run's rows. The methods are generated
(`node ../go/gen/gen_mgmt.mjs`) from `../go/gen/mgmt_ops.json`; do not edit `bivrotha/admin_gen.py`.

Tests: `pip install -e . pytest && pytest` (includes the shared `conformance.json` cases).

## Flags

Flags are evaluated in-process from the cached ruleset (no request per call), with the same
hash and rules as the engine and every other SDK (pinned by `sdk/flags-v2-vectors.json`). Pass
the account id once known as `subject`, so a person sees one variant on every device. A random
assignment sends one `$exposure` event per subject (needs `analytics`).

```python
bv.set_consent(["analytics", "personalization"])
bv.flag("checkout", "acct_1", traits={"plan": "pro"})      # "b"
bv.flag_value("limit", "acct_1", 10)                         # typed: 20
```

## Compatibility and support

- Feature support across every SDK: [SDK support matrix](SUPPORT-MATRIX.md). Every SDK runs the one shared conformance file (`sdk/conformance.json`, `testdata/conformance.json` in this repo): consent gating, batching, retries, UUIDv7 ids, purposes.
- Versioning: semver. Before 1.0 a minor release may change the API and says so in `CHANGELOG.md`; see the [stability promise](STABILITY.md).
- `client_id`/`client_secret` are exchanged at `token_url` (default `https://app.bivrotha.com/api/oauth/token`).
- This repository is a read-only mirror of the SDK in the Bivrotha monorepo. Open issues [here](https://github.com/bivrotha-dev/bivrotha-py/issues/new?template=sdk.yml); changes land upstream and sync automatically.
