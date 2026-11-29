#!/usr/bin/env node
/**
 * main's own Wikidata and Commons readers (frontend/src/services, scripts), run as they
 * are for the Python adapters (vega/sources/wikidata.py), which read the JSON printed
 * here and write typed rows. Nothing is stored by this script.
 *
 *   node backend/sources/bridge.mjs club <uefa id|Q id>
 *   node backend/sources/bridge.mjs identity <name> <country>
 *   node backend/sources/bridge.mjs stadium <Q id>
 *   node backend/sources/bridge.mjs portraits '<json array of names>'
 *   node backend/sources/bridge.mjs plans
 *   node backend/sources/bridge.mjs projection <open-cups|openligadb|nations-results> '<query string>'
 *     main's own source projection (scripts/source-projections), which fetches its source
 *     and normalizes it: prints {status, body}.
 *   node backend/sources/bridge.mjs projections <open-cups|openligadb|nations-results> '<json array of query strings>'
 *     the same for several editions in one process, each URL fetched once: prints [{status, body}, …].
 */
import { readFileSync } from "node:fs";
import { fetchWikidataClub } from "../../dashboard/frontend/src/services/wikidata-club.js";
import { resolveClubIdentity } from "../../dashboard/frontend/src/services/wikidata-club-identity.js";
import { fetchWikidataStadium } from "../../dashboard/frontend/src/services/wikidata-stadium.js";
import { stadiumPlans } from "../../dashboard/frontend/src/services/stadium-plans.js";
import { findCoachPortraitBatch } from "./coach-portrait-source.mjs";

const [command, ...args] = process.argv.slice(2);
let out;
if (command === "club") out = await fetchWikidataClub(args[0]);
else if (command === "identity") out = await resolveClubIdentity(args[0], args[1]);
else if (command === "stadium") out = await fetchWikidataStadium(args[0]);
else if (command === "clubs") {
  const batch = JSON.parse(args[0] || "[]");
  if (!Array.isArray(batch)) process.exit(2);
  out = [];
  for (const item of batch) {
    try {
      const ref = item.uefa || item.qid || (await resolveClubIdentity(item.name, item.country));
      const club = ref ? await fetchWikidataClub(ref) : null;
      out.push({ team: item.team, club: club ?? null, error: false });
    } catch {
      out.push({ team: item.team, club: null, error: true });
    }
  }
} else if (command === "stadiums") {
  const qids = JSON.parse(args[0] || "[]");
  if (!Array.isArray(qids)) process.exit(2);
  out = [];
  for (const qid of qids) {
    out.push((await fetchWikidataStadium(qid)) ?? null);
  }
} else if (command === "portraits") out = Object.fromEntries(await findCoachPortraitBatch(JSON.parse(args[0])));
else if (command === "plans") {
  const source = readFileSync(new URL("../../dashboard/frontend/src/services/stadium-plans.js", import.meta.url), "utf8");
  out = Object.fromEntries([...new Set(source.match(/\bQ[1-9]\d{0,11}(?=:)/g) || [])].map((id) => [id, stadiumPlans(id)]));
} else if (command === "projection") {
  if (!["open-cups", "openligadb", "nations-results"].includes(args[0])) process.exit(2);
  const { GET } = await import(`./projections/${args[0]}.mjs`);
  const response = await GET(new Request(`http://bridge/api/${args[0]}?${args[1] || ""}`));
  out = { status: response.status, body: await response.json().catch(() => null) };
} else if (command === "projections") {
  // Several editions of one projection in one process, in order: each URL is fetched once and its answer, success or
  // failure, given to every edition that asks for it (FAILURE_MODES.md §37: one read of results.csv per pass).
  if (!["open-cups", "openligadb", "nations-results"].includes(args[0])) process.exit(2);
  const queries = JSON.parse(args[1] || "[]");
  if (!Array.isArray(queries) || !queries.every((q) => typeof q === "string")) process.exit(2);
  const { GET } = await import(`./projections/${args[0]}.mjs`);
  const fetchOnce = globalThis.fetch, read = new Map();
  globalThis.fetch = async (url, init) => {
    const key = String(url);
    if (!read.has(key))
      read.set(key, fetchOnce(url, init).then(async (r) => ({ status: r.status, headers: [...r.headers], body: await r.arrayBuffer() })));
    const got = await read.get(key);
    return new Response([101, 204, 205, 304].includes(got.status) ? null : got.body.slice(0), { status: got.status, headers: got.headers });
  };
  out = [];
  for (const query of queries) {
    const response = await GET(new Request(`http://bridge/api/${args[0]}?${query}`));
    out.push({ status: response.status, body: await response.json().catch(() => null) });
  }
} else {
  console.error("unknown command");
  process.exit(2);
}
process.stdout.write(JSON.stringify(out ?? null));
