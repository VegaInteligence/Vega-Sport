// The privacy page's table « Cookies et stockage du navigateur » names every cookie and storage key the site keeps
// in a visitor's browser. Written before the correction (10 December 2026): the table lacked the language cookie
// (`vega.lang`, one year) and 14 other keys the code writes.
//
// Failure modes and expected outcomes:
//  S1 A key the code writes is absent from the page. Expected: every key found in the code is named in the
//     table, inside <code>.
//  S2 The scan finds too little (constants renamed, files moved) and the test passes empty. Expected: the scan
//     finds at least the keys known on 10 December 2026.
//  S3 A key built from another (`${KEY}.at`) escapes the scan. Expected: named here, and checked like the others.
//  S4 The page names a key the code no longer has. Expected: every site key the table names exists in the code
//     (the account's cookies belong to Neon Auth: not the site's code, left out).
//  S5 An event name (« vega:theme ») or a write probe that is removed at once is taken for a key. Expected: only a
//     name given to a *KEY / *COOKIE / STORE constant, or passed to a storage call, counts.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const frontend = path.join(root, "dashboard/frontend");
const PAGE = path.join(frontend, "src/content/legal-privacy.jsx");
// A name is a key when it is given to a constant that says so, or handed to the browser's storage (S5).
const KEY_NAME = new RegExp(
  "(?:\\b(?:[A-Z_]*(?:KEY|COOKIE)[A-Z_]*|STORE)\\s*=|Storage\\??\\.(?:getItem|setItem|removeItem)\\()\\s*" +
    "[\"'`]((?:vega|statarena|orion)[.:][A-Za-z0-9.:_-]+)[\"'`]",
  "g",
);
// S3: keys built from another.
const DERIVED = ["statarena.visitor-country.v1.at"];
// S2: what the scan must at least find.
const KNOWN = [
  "orion.preferences.v1",
  "statarena.language",
  "statarena.preferred-competition.v1",
  "statarena.research.v1",
  "statarena.theme",
  "statarena.visitor-country.v1",
  "statarena:page-seasons:v1",
  "vega.account.hint.v1",
  "vega.account.merged.v1",
  "vega.consent-region.v1",
  "vega.consent.v1",
  "vega.device.push.v1",
  "vega.fantasy.autosync.v1",
  "vega.fantasy.squads.v1",
  "vega.fantasy.v1",
  "vega.home.v1",
  "vega.lang",
  "vega.lang.ask",
  "vega.match-alerts.v1",
  "vega.notifications.v1",
  "vega.preselect.v1",
  "vega.preview-feedback.v1",
  "vega:back-labels",
  "vega:broadcast-country",
  "vega:calendar-folded",
  "vega:tabs",
];

function sources(dir, out = []) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.name === "node_modules" || entry.name.startsWith(".")) continue;
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) sources(full, out);
    else if (/\.(?:js|jsx|mjs)$/.test(entry.name)) out.push(full);
  }
  return out;
}

function keysInCode() {
  const files = [
    ...sources(path.join(frontend, "src")),
    ...sources(path.join(frontend, "app")),
    ...sources(path.join(root, "dashboard/shared")),
    path.join(frontend, "proxy.js"),
  ].filter((file) => file !== PAGE);
  const found = new Map();
  for (const file of files) {
    for (const match of fs.readFileSync(file, "utf8").matchAll(KEY_NAME)) {
      if (!found.has(match[1])) found.set(match[1], path.relative(root, file));
    }
  }
  for (const name of DERIVED) found.set(name, "derived");
  return found;
}

const namedOnPage = () =>
  new Set([...fs.readFileSync(PAGE, "utf8").matchAll(/<code>([^<]+)<\/code>/g)].map((match) => match[1].trim()));

test("PRIVACY-1: the scan finds the keys known today, and no event name", () => {
  const found = keysInCode();
  for (const name of KNOWN) assert.ok(found.has(name), `the scan no longer finds ${name}`);
  for (const event of ["vega:theme", "vega:language", "vega:defer-image", "vega:consent-open", "statarena.language.probe"]) {
    assert.ok(!found.has(event), `${event} is not a kept key`);
  }
});

test("PRIVACY-2: every key the site keeps in the browser is named in the privacy page's table", () => {
  const page = namedOnPage();
  const missing = [...keysInCode()].filter(([name]) => !page.has(name)).map(([name, file]) => `${name} (${file})`);
  assert.deepEqual(missing, [], "keys the code writes and the privacy page does not name");
});

test("PRIVACY-3: the table names no site key the code no longer has", () => {
  const found = keysInCode();
  const stale = [...namedOnPage()].filter((name) => /^(?:vega|statarena|orion)[.:]/.test(name) && !found.has(name));
  assert.deepEqual(stale, []);
});
