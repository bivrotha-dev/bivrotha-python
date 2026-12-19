# SDK versioning and stability promise

Applies to every package under `sdk/` (browser, Node, mobile and server SDKs, CLI, MCP server).

## Versions

- Every SDK follows [semver](https://semver.org/): `MAJOR.MINOR.PATCH`.
- Each SDK has a `CHANGELOG.md` (Keep a Changelog format). Every release has an entry, and every
  breaking change is listed under **Changed** or **Removed** with the migration.
- A release is a git tag `vX.Y.Z` on the SDK's mirror repo. The release workflow refuses a tag that
  does not match the version in the package manifest, attaches the built artifact with a build
  provenance attestation, and publishes to the registry (npm with `--provenance`).

## Before 1.0 (today)

- `0.x` minors may change the public API. They do so only when the change is listed in the changelog,
  and the previous minor keeps receiving security fixes for 90 days.
- Wire behaviour that protects end users never loosens in any release: nothing is sent before
  consent, revoking purges local data, personalization reads fail closed without the
  personalization purpose.

## 1.0 and after: the promise

An SDK reaches 1.0 when it passes its conformance suite (its section of
`sdk/conformance.json`) against the live edge in CI and its surface in `sdk/surface.json` has not changed
for one minor release. From 1.0:

1. **No breaking change without a major version.** Removing or renaming a public symbol, changing a
   signature, a default, or the meaning of a return value is breaking.
2. **Deprecate before removing.** A deprecated symbol keeps working for at least 12 months and one
   major version (see the [deprecation policy](deprecation-policy.md)); it is marked in code
   (`@deprecated`, `@available(*, deprecated)`, `[Obsolete]` …) and in the changelog.
3. **Wire compatibility.** A 1.x SDK keeps working against the edge for the life of the edge's `/v1`
   routes. Events queued on disk by an older 1.x release are delivered by a newer one.
4. **Supported platforms** (minimums only rise in a minor with 90 days' notice in the changelog):
   iOS 13 / macOS 10.15, Android API 26 / JDK 17 (Kotlin), JDK 11 (Java), React Native 0.70 (Hermes
   with BigInt), Flutter 3.10 / Dart 3, Unity 2021.3, Python 3.10, Go 1.22, Ruby 3.1, PHP 8.1,
   .NET 8, Rust 1.75, Node 18.
5. **Security fixes** go to the latest minor of the current and previous major.

## What is not covered

Symbols marked experimental or internal, test helpers, debug output and log text, and the exact
timing of batches and retries.
