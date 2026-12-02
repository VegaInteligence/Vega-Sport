// The club report's season-end card (src/server/report-cards.jsx): its subtitle prints the replays the projection
// ran, in the report's language (FAILURE_MODES, « Projections à 10 000 rejeux au-dessus de forecast-v3 (PR #248) »).
import test from "node:test";
import assert from "node:assert/strict";
import { compile, renderToStaticMarkup, src } from "./support/render-component.mjs";

const imports = ["services/curve-badges.js", "services/reports.js", "services/grades.js", "brand-mark.js"];
const stubs = Object.fromEntries(await Promise.all(imports.map(async (file) => [`../${file}`, await src(file)])));
const { card } = await compile("server/report-cards.jsx", stubs);

const club = (replays) => ({
  kind: "club", id: "t1", season: "2026/2027", title: "Real Madrid", generatedAt: "2026-11-16T10:00:00.000Z",
  club: { name: "Real Madrid", imageUrl: null, country: "ESP", league: "LaLiga" },
  outlook: { league: "l1", replays, played: 12, points: 30, projectedPoints: 92.7, position: 2, teams: 20, title: 32.2, top4: 100, relegation: 0 },
});
const seasonEnd = (report, lang) => renderToStaticMarkup(card(report, 5, {}, lang));

test("the season-end card prints the replays its projection ran, in the report's language", () => {
  assert.match(seasonEnd(club(10_000), "fr"), /LaLiga · 10 000 fins de saison simulées après 12 journées/);
  assert.match(seasonEnd(club(10_000), "en"), /LaLiga · 10,000 simulated season endings after 12 matchdays/);
  assert.match(seasonEnd(club(10_000), "de"), /LaLiga · 10\.000 simulierte Saisonenden nach 12 Spieltagen/);
  // A projection read without the number: the count is unknown, never the old fixed 1 000.
  const unknown = seasonEnd(club(null), "fr");
  assert.match(unknown, /LaLiga · — fins de saison simulées après 12 journées/);
  assert.doesNotMatch(unknown, /1\s000/);
});
