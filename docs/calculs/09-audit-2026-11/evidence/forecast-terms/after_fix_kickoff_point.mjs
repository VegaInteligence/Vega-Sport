// Read-only: what the live curve's kick-off point will be once it starts from the published expected goals
// (FAILURE_MODES §92.3), against the published forecast and against today's kick-off point.
// Usage: node after_fix_kickoff_point.mjs <fixtures.json> <path to dashboard/shared/inplay.js> [n]
import { readFileSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [file, shared, n = "40"] = process.argv.slice(2);
const { timeline } = await import(pathToFileURL(shared));
const B = "https://dngp6kh9jx2bl.cloudfront.net";
const matches = JSON.parse(readFileSync(file)).data.matches.filter((m) => m.forecast && m.rates).slice(0, Number(n));
const rows = [];
for (const m of matches) {
  const res = await fetch(`${B}/api/forecasts/live?match=${m.id}`);
  if (!res.ok) { console.log(m.id, "live read", res.status); continue; }
  const live = await res.json();
  const model = { ...live.inplay, version: live.model.version };
  const after = timeline(m.rates.home, m.rates.away, [], model, live.rho, 0, false)[0];
  rows.push({ id: m.id, lineups: Boolean(live.lineups), version: live.model.version, published: m.forecast.home, now: live.points[0].home, after: after.home,
    ratesPublished: m.rates, ratesNow: live.rates });
  await new Promise((r) => setTimeout(r, 150));
}
const plain = rows.filter((r) => !r.lineups);
const stat = (key) => { const g = plain.map((r) => Math.abs(r[key] - r.published) * 100); return `mean ${(g.reduce((a, b) => a + b, 0) / g.length).toFixed(2)} pt, max ${Math.max(...g).toFixed(2)} pt, over 2 pt on ${g.filter((x) => x > 2).length}, over 5 pt on ${g.filter((x) => x > 5).length}`; };
console.log(`${rows.length} matches read (${rows.length - plain.length} with confirmed line-ups), in-play model ${[...new Set(rows.map((r) => r.version))]}, ${new Date().toISOString()}`);
console.log(`home win, kick-off point against the published forecast, without line-ups (${plain.length}):`);
console.log(`  today (rates rebuilt from the Elo's coefficients): ${stat("now")}`);
console.log(`  after the fix (published rates, same in-play model): ${stat("after")}`);
writeFileSync("after_fix_kickoff_point.rows.json", JSON.stringify(rows, null, 1));
