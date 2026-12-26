#!/usr/bin/env node
// Release helpers every SDK mirror's workflow runs. tools/sdk-mirror.sh copies this file to
// .github/promote.mjs of each mirror; tools/dev/publish-web-sdks.sh calls it in the monorepo.
// No dependencies: Node 18+ only.
//
//   promote.mjs notes <version> [CHANGELOG.md]    print the version's changelog section
//                                                 (the body of the GitHub release)
//   promote.mjs guard <version> [CHANGELOG.md]    exit 1 unless the section exists and carries
//                                                 its migration and deprecation notes
//                                                 (BREAKING_ACK=<version> waives the second rule)
//   promote.mjs promote [--name <pkg>] [--force] [--dry-run]
//                                                 move npm `latest` and `latest-stable` to the
//                                                 release on `next` once it has soaked
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const HOUR = 3_600_000;
/** How long a release stays on `next` before `latest` moves to it. */
export const SOAK = { patch: 72 * HOUR, minor: 7 * 24 * HOUR };

/** [major, minor, patch] of a version; a prerelease or build suffix is ignored. */
const parts = (v) => {
  const m = /^v?(\d+)\.(\d+)\.(\d+)/.exec(String(v));
  if (!m) throw new Error(`not a version: ${v}`);
  return [Number(m[1]), Number(m[2]), Number(m[3])];
};
const isPrerelease = (v) => String(v).includes("-");
/** <0, 0 or >0 as a is older than, the same as or newer than b (by major.minor.patch). */
export function compare(a, b) {
  const [x, y] = [parts(a), parts(b)];
  return x[0] - y[0] || x[1] - y[1] || x[2] - y[2];
}

/**
 * The version `latest` and `latest-stable` should move to now, or null.
 * `distTags` and `time` are `npm view <name> dist-tags time --json`. The release on `next` is
 * promoted when it is not a prerelease, is newer than `latest` (or than `latest-stable`), and was
 * published long enough ago: 72 hours for a patch of the minor `latest` is on, 7 days for a new
 * minor or major. `force` skips the soak (security fixes).
 */
export function promote({ distTags = {}, time = {}, now = Date.now(), force = false }) {
  const next = distTags.next;
  if (!next || isPrerelease(next)) return null;
  const { latest, "latest-stable": stable } = distTags;
  const behind = (tag) => !tag || compare(next, tag) > 0;
  if (!behind(latest) && !behind(stable)) return null;
  if (force) return next;
  const published = Date.parse(time[next]);
  if (Number.isNaN(published)) return null;
  const [major, minor] = parts(next);
  const patch = latest && parts(latest)[0] === major && parts(latest)[1] === minor;
  return now - published >= (patch ? SOAK.patch : SOAK.minor) ? next : null;
}

/** [{version, body}] of a Keep a Changelog file, in file order; `[Unreleased]` is not a version. */
export function sections(changelog) {
  const out = [];
  let open = null;
  for (const line of String(changelog).split("\n")) {
    if (/^## /.test(line)) {
      const m = /^## \[?v?(\d+\.\d+\.\d+[^\]\s]*)\]?(?:\s|$)/.exec(line);
      open = m ? { version: m[1], lines: [] } : null;
      if (open) out.push(open);
    } else if (open) open.lines.push(line);
  }
  return out.map((s) => ({ version: s.version, body: s.lines.join("\n").trim() }));
}

/** The changelog section of a version (without its heading), or null when there is none. */
export const notes = (changelog, version) =>
  sections(changelog).find((s) => s.version === String(version).replace(/^v/, ""))?.body ?? null;

const has = (body, ...names) => new RegExp(`^### (${names.join("|")})\\b`, "m").test(body);

/**
 * What stops a release of `version` (an empty list lets it through):
 * 1. the changelog has no `## [version]` section;
 * 2. the section has `### Changed` or `### Removed` but no `### Migration`;
 * 3. the version is a new minor or major (X.Y.0, release candidates included) whose section has
 *    `### Changed` or `### Removed`, and the section of the release before it has no
 *    `### Deprecated`: nobody was warned. `ack` (the repo variable BREAKING_ACK) set to the
 *    version waives this rule for a break that could not wait (security).
 */
export function guard(changelog, version, ack = "") {
  const v = String(version).replace(/^v/, "");
  const all = sections(changelog);
  const at = all.findIndex((s) => s.version === v);
  if (at < 0) return [`CHANGELOG.md has no "## [${v}]" section`];
  const body = all[at].body;
  if (!has(body, "Changed", "Removed")) return [];
  const errors = [];
  if (!has(body, "Migration"))
    errors.push(`${v} has "### Changed" or "### Removed" but no "### Migration" section`);
  const base = parts(v).join(".");
  const previous = all.slice(at + 1).find((s) => parts(s.version).join(".") !== base);
  const newMinor = parts(v)[2] === 0;
  const acked = String(ack ?? "").replace(/^v/, "") === v;
  if (newMinor && previous && !has(previous.body, "Deprecated") && !acked) {
    const before = previous.version;
    errors.push(`${v} changes or removes what ${before} did not list under "### Deprecated"`);
    errors.push(`deprecate it in a patch release first, or set the variable BREAKING_ACK=${v}`);
  }
  return errors;
}

const npm = (args, opts = {}) => execFileSync("npm", args, { encoding: "utf8", ...opts });

function runPromote(argv) {
  const flag = (name) => argv.includes(name);
  const name = flag("--name")
    ? argv[argv.indexOf("--name") + 1]
    : JSON.parse(readFileSync("package.json", "utf8")).name;
  if (!name) throw new Error("promote: no package name (--name, or run where package.json is)");
  let view;
  try {
    view = JSON.parse(npm(["view", name, "dist-tags", "time", "--json"], { stdio: "pipe" }));
  } catch (e) {
    if (!/E404/.test(`${e.stdout ?? ""}${e.stderr ?? ""}`)) throw e;
    console.log(`${name}: not on npm, nothing to promote`);
    return;
  }
  const distTags = view["dist-tags"] ?? {};
  const version = promote({ distTags, time: view.time, force: flag("--force") });
  const state = `next=${distTags.next ?? "-"} latest=${distTags.latest ?? "-"}`;
  if (!version) {
    console.log(`${name}: nothing to promote (${state})`);
    return;
  }
  for (const tag of ["latest", "latest-stable"]) {
    if (flag("--dry-run")) console.log(`${name}: would tag ${version} ${tag} (${state})`);
    else npm(["dist-tag", "add", `${name}@${version}`, tag], { stdio: "inherit" });
  }
}

function main([command, ...argv]) {
  if (command === "promote") {
    runPromote(argv);
    return;
  }
  const [version, file = "CHANGELOG.md"] = argv;
  if (!version || (command !== "notes" && command !== "guard"))
    throw new Error("usage: promote.mjs notes|guard <version> [CHANGELOG.md] | promote [--force]");
  const changelog = readFileSync(file, "utf8");
  if (command === "guard") {
    const errors = guard(changelog, version, process.env.BREAKING_ACK);
    if (errors.length) throw new Error(`release guard:\n- ${errors.join("\n- ")}`);
    console.log(`release guard: ${version} ok`);
    return;
  }
  const body = notes(changelog, version);
  if (body === null) throw new Error(`${file} has no "## [${version}]" section`);
  process.stdout.write(`${body}\n`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    main(process.argv.slice(2));
  } catch (e) {
    console.error(e.message);
    process.exit(1);
  }
}
