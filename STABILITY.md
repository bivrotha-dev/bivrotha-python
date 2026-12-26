# SDK versioning and stability promise

Applies to every package under `sdk/` (browser, Node, mobile and server SDKs, CLI, MCP server).

## Versions

- Every SDK follows [semver](https://semver.org/): `MAJOR.MINOR.PATCH`.
- Each SDK has a `CHANGELOG.md` (Keep a Changelog format). Every release has an entry, and every
  breaking change is listed under **Changed** or **Removed** with a **Migration** section that says
  how to move. The file ships in the package, and the version's section is the body of its GitHub
  release.
- A release is a git tag `vX.Y.Z` on the SDK's mirror repo. The release workflow refuses a tag that
  does not match the version in the package manifest or whose changelog section breaks the rules
  below, attaches the built artifact with a build provenance attestation, and publishes to the
  registry (npm with `--provenance`, under the `next` tag: see [Release channels](#release-channels)).

## Before 1.0 (today)

- **Notice.** A `0.x` minor may change the public API, but not unannounced. A breaking minor is
  announced at least 14 days before it is released: in the [changelog](https://bivrotha.com/docs/changelog), and in the
  SDK's `CHANGELOG.md` under `## [Unreleased]` as `### Breaking (next minor)`.
- **Deprecate first.** The symbol is marked deprecated (`@deprecated`, or the language's
  equivalent) in a patch release of the current minor before the minor that changes or removes it.
  Where the old behaviour can be kept, it logs one warning per process. The release job enforces
  this: a new minor whose changelog section has `### Changed` or `### Removed` is refused unless
  the section of the release before it has `### Deprecated`. A security fix that cannot wait is
  released with the repo variable `BREAKING_ACK=<version>`, and its changelog entry says so.
- **Migration notes.** A release whose section has `### Changed` or `### Removed` must also have
  `### Migration`; the release job refuses the tag without it.
- **Security fixes.** The previous minor keeps receiving security fixes for 90 days.
- **`latest` does not move the day a release is cut.** A release is published under `next`;
  `latest` follows 72 hours later for a patch and 7 days later for a new minor
  (see [Release channels](#release-channels)).
- **Pinning.** To stay put, pin an exact version or a tilde range (`~0.4.0`). A caret range on 0.x
  (`^0.4.0`) already excludes `0.5.0`.
- The 12-month deprecation window in rule 2 below is a promise from 1.0 on. Before 1.0 a symbol
  deprecated in minor `N` is still there in `N+1`, can be removed in `N+2`, and is never removed
  sooner than 90 days after the release that deprecated it; the wire behaviour of an old SDK is
  covered by the 12 months of the [deprecation policy](https://bivrotha.com/docs/deprecation-policy). Each symbol on the
  way out warns once per process with a `BV-DEP-NNNN` code listed in the policy
  (`BIVROTHA_SILENCE_DEPRECATIONS=1` turns the warnings off).
- Releases up to 0.4.x were cut before these rules: they had no notice period (0.2.0, 0.3.0 and
  0.4.0 are dated 2026-12-17 and 2026-12-18), and `latest` moved to each one when it was published.
- 0.5.0 (2026-12-22) was released with a one-off waiver of the rules above: no 14-day notice, no
  deprecation patch release before it, no release candidate on the registries without channels, and
  npm `latest` moved to it on the day. Each affected `CHANGELOG.md` says so and has its Migration notes.
- Wire behaviour that protects end users never loosens in any release: nothing is sent before
  consent, revoking purges local data, personalization reads fail closed without the
  personalization purpose.

## Release channels

npm packages (`@bivrotha/*`) have three channels, as dist-tags:

| Tag | What it is | When it moves |
|---|---|---|
| `next` | The newest stable release | When the release is published |
| `latest`, `latest-stable` | The newest release that has soaked | 72 hours after a patch is published, 7 days after a new minor; at once for a security fix |
| `rc` | The newest prerelease (`X.Y.Z-rc.N`) | When the prerelease is published |

- `npm i @bivrotha/sdk` installs the soaked release. `npm i @bivrotha/sdk@next` installs a release
  the day it is cut. `npm view @bivrotha/sdk dist-tags` shows where each tag points.
- A patch is a release with the same `MAJOR.MINOR` as the version `latest` is on. The check runs
  once a day (06:00 UTC), so `latest` moves within a day after the soak ends.
- The dashboard's release channel resolves `latest-stable`, so a property on a channel only ever
  loads soaked versions.
- To pin, use an exact version or a tilde range (`~0.4.0`); the CDN URL takes the same version.
- Registries without channels (PyPI, RubyGems, crates.io, Maven Central, NuGet, pub.dev, Packagist,
  the Go module proxy, SwiftPM, OpenUPM): a new minor is published as `X.Y.0-rc.1` first and as
  `X.Y.0` 7 days later. Their resolvers skip prereleases unless you ask for one.
- What changed in a release is in three places: `CHANGELOG.md` inside the package, the notes of the
  GitHub release for its tag, and the [changelog](https://bivrotha.com/docs/changelog), which names package versions, has
  an RSS feed and can be filtered to breaking changes.
- The version `0.0.0-stage` on npm is a placeholder from before the first release, not a release:
  do not install it. npm does not allow removing it, so it carries a deprecation notice instead.

## 1.0 and after: the promise

An SDK reaches 1.0 when it passes its conformance suite (its section of
`sdk/conformance.json`, run the way the [conformance kit](https://bivrotha.com/docs/sdk-conformance) runs it) against the live edge in CI and its surface in `sdk/surface.json` has not changed
for one minor release. From 1.0:

1. **No breaking change without a major version.** Removing or renaming a public symbol, changing a
   signature, a default, or the meaning of a return value is breaking.
2. **Deprecate before removing.** A deprecated symbol keeps working for at least 12 months and one
   major version (see the [deprecation policy](https://bivrotha.com/docs/deprecation-policy)); it is marked in code
   (`@deprecated`, `@available(*, deprecated)`, `[Obsolete]` …) and in the changelog.
3. **Wire compatibility.** A 1.x SDK keeps working against the edge for the life of the edge's `/v1`
   routes. Events queued on disk by an older 1.x release are delivered by a newer one.
4. **Supported platforms.** The minimum runtime of every SDK is in
   [Minimum runtimes](#minimum-runtimes), read from each package's manifest. For React Native that
   is React Native 0.70 and Expo SDK 47+ (Expo Go and development builds); the versions it is tested
   on are in the package README's [Compatibility and support](https://github.com/bivrotha-dev/bivrotha-react-native#compatibility-and-support).
   A minimum only rises in a minor release, with 90 days' notice in the changelog.
5. **Security fixes** go to the latest minor of the current and previous major.

## What is not covered

Symbols marked experimental or internal, test helpers, debug output and log text, and the exact
timing of batches and retries.
