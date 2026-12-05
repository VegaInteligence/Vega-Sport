// Mechanical guard (MC-05 / dot_claude MC-03): enforces public Read API and Live API
// provider neutrality — no public URL route path literal, route regex, or query parameter
// name may expose upstream data-provider branding.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const API_SRC = path.resolve(HERE, "../src");
const ROUTES_DIR = path.join(API_SRC, "routes");

const FORBIDDEN_PROVIDERS = [
  "pitchapi",
  "opta",
  "panna",
  "pannadata",
  "transfermarkt",
  "thesports",
  "sportscore",
  "openfootball",
  "openligadb",
  "wikidata",
  "sportsapi",
  "fbref",
  "understat",
];

const PROVIDER_RE = new RegExp(`(${FORBIDDEN_PROVIDERS.join("|")})`, "i");

function stripComments(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, (m) => m.replace(/[^\n]/g, " "))
    .replace(/(^|[^:\\"'`])\/\/[^\n]*/g, "$1");
}

function lineOf(source, index) {
  return source.slice(0, index).split("\n").length;
}

function targetFiles() {
  const routes = fs
    .readdirSync(ROUTES_DIR)
    .filter((name) => name.endsWith(".mjs"))
    .sort()
    .map((name) => path.join(ROUTES_DIR, name));
  return [...routes, path.join(API_SRC, "route-family.mjs"), path.join(API_SRC, "live.mjs")];
}

test("MC-05a: public Read API and Live API route paths never contain upstream provider names", () => {
  const files = targetFiles();
  assert.ok(files.length >= 20, `expected >= 20 route/API files, found ${files.length}`);

  const routePaths = new Set();
  const violations = [];

  // String/template route path literals: "/api/...", '/live/...'
  const pathLiteralRe = /["'`]((?:\/(?:api|live)\/[A-Za-z0-9_./:${}-]*))["'`]/g;
  // Regex route matchers: /^\/api\/.../, /^\/live\/.../
  const pathRegexRe = /\/\^\\\/(?:api|live)\\\/[^/\n]+\//g;

  for (const file of files) {
    const rel = path.relative(API_SRC, file).split(path.sep).join("/");
    const cleaned = stripComments(fs.readFileSync(file, "utf8"));

    for (const match of cleaned.matchAll(pathLiteralRe)) {
      const value = match[1];
      routePaths.add(value);
      const hit = value.match(PROVIDER_RE);
      if (hit) {
        violations.push(`${rel}:${lineOf(cleaned, match.index)} route literal "${value}" exposes provider "${hit[1]}"`);
      }
    }

    for (const match of cleaned.matchAll(pathRegexRe)) {
      const value = match[0];
      routePaths.add(value);
      const hit = value.match(PROVIDER_RE);
      if (hit) {
        violations.push(`${rel}:${lineOf(cleaned, match.index)} route regex ${value} exposes provider "${hit[1]}"`);
      }
    }
  }

  assert.ok(routePaths.size >= 30, `expected >= 30 extracted route paths, found ${routePaths.size}`);
  assert.deepEqual(violations, [], `Provider-branded public API routes found:\n${violations.join("\n")}`);
});

test("MC-05b: public Read API and Live API query parameter keys never contain upstream provider names", () => {
  const files = targetFiles();
  const paramKeys = new Set();
  const violations = [];

  const qparamRe = /\b(?:params|searchParams|query)\.(?:get|getAll|has)\(\s*["']([^"']+)["']\s*\)/g;

  for (const file of files) {
    const rel = path.relative(API_SRC, file).split(path.sep).join("/");
    const cleaned = stripComments(fs.readFileSync(file, "utf8"));

    for (const match of cleaned.matchAll(qparamRe)) {
      const key = match[1];
      paramKeys.add(key);
      const hit = key.match(PROVIDER_RE);
      if (hit) {
        violations.push(`${rel}:${lineOf(cleaned, match.index)} query parameter "${key}" exposes provider "${hit[1]}"`);
      }
    }
  }

  assert.ok(paramKeys.size >= 20, `expected >= 20 extracted query parameters, found ${paramKeys.size}`);
  assert.deepEqual(violations, [], `Provider-branded query parameters found:\n${violations.join("\n")}`);
});
