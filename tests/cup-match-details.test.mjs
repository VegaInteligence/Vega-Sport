// GH #376 / VI-198 (docs/audits/2026-12-04/cup-match-details-failure-modes.md, CMD-08).
// Written BEFORE frontend wiring changes (AGENTS.md):
// - resultsAsOpenCup & normalizeSupplementalCup preserve RDS match `id` when present, omit when absent.
// - combineCupLegs attaches `id` to each individual leg and clears parent card `id: null` (zero nested <a>).
// - CupCompetition & NationsCompetition link `/^m_/` RDS IDs to `/matchs/?id=...` while keeping
//   `world-cup-history` Fjelstul archive keys on `/matchs/?cdm=...` and uncollected matches as plain `<div>`.
import test from "node:test";
import assert from "node:assert/strict";
import {
  normalizeOpenCup,
  normalizeSupplementalCup,
  resultsAsOpenCup,
  cupMatchHref,
} from "../dashboard/frontend/src/services/cup-matches.js";
import { combineCupLegs } from "../dashboard/frontend/src/services/knockout-bracket.js";
import { withWorldCupKeys } from "../dashboard/frontend/src/services/worldcup-matches.js";

test("CMD-08a: resultsAsOpenCup and normalizeSupplementalCup preserve RDS id only when present", () => {
  const results = normalizeOpenCup(
    resultsAsOpenCup([
      { id: "m_v0751234", date: "2026-01-18", home: "Morocco", away: "Senegal", score: [3, 0], status: "finished" },
      { date: "2024-01-14", home: "Nigeria", away: "Equatorial Guinea", score: [1, 1], status: "finished" },
    ]),
  );
  assert.equal(results[0].id, "m_v0751234");
  assert.equal("id" in results[1], false);

  const supp = normalizeSupplementalCup(
    [
      { id: "m_v0880001", date: "2026-10-28", home: "Arsenal", away: "Bolton", ft_home: "5", ft_away: "1", gw: "3" },
      { date: "2026-09-10", home: "Barnet", away: "York", ft_home: "1", ft_away: "0", gw: "1" },
    ],
    [
      { id: "m_v0880002", date: "2026-12-20", home: "Chelsea", away: "Fulham", gw: "4" },
      { date: "2026-12-21", home: "Oldham", away: "Rochdale", gw: "4" },
    ],
  );
  assert.equal(supp.find((m) => m.home === "Arsenal").id, "m_v0880001");
  assert.equal("id" in supp.find((m) => m.home === "Barnet"), false);
  assert.equal(supp.find((m) => m.home === "Chelsea").id, "m_v0880002");
  assert.equal("id" in supp.find((m) => m.home === "Oldham"), false);
});

test("CMD-08b: combineCupLegs puts id on each leg and sets parent id to null (zero nested anchors)", () => {
  const raw = normalizeOpenCup([
    { id: "m_v0900001", date: "2025-04-08", team1: "Flamengo", team2: "Palmeiras", round: "Semi-finals", score: { ft: [2, 1] } },
    { id: "m_v0900002", date: "2025-04-15", team1: "Palmeiras", team2: "Flamengo", round: "Semi-finals", score: { ft: [1, 1] } },
  ]);
  const combined = combineCupLegs(raw);
  assert.equal(combined.length, 1);
  assert.equal(combined[0].id, null, "combined tie card must have id=null so MatchCard renders <div> around leg <Link>s");
  assert.deepEqual(
    combined[0].legs.map((l) => l.id),
    ["m_v0900001", "m_v0900002"],
  );
});

test("CMD-08c: cupMatchHref routes m_ IDs to /matchs/?id=... and preserves cdm archive keys", () => {
  const href = (page, params) => page + "?" + new URLSearchParams(params);
  assert.equal(cupMatchHref(href, "m_v0751234", { archivedWorldCup: false }), "/matchs/?id=m_v0751234");
  assert.equal(cupMatchHref(href, "m_3uGyGd", { archivedWorldCup: true }), "/matchs/?id=m_3uGyGd");
  assert.equal(cupMatchHref(href, "M-1998-64", { archivedWorldCup: true }), "/matchs/?cdm=M-1998-64");
  assert.equal(cupMatchHref(href, "M-1998-64", { archivedWorldCup: false }), null);
  assert.equal(cupMatchHref(href, "", { archivedWorldCup: false }), null);
  assert.equal(cupMatchHref(null, "m_v0751234", { archivedWorldCup: false }), null);

  // withWorldCupKeys must not clobber an existing m_ RDS ID
  const existing = [{ key: "open:0", id: "m_3uGyGd", date: "2022-12-18", home: "Argentina", away: "France", roundName: "Final", status: "finished" }];
  const merged = withWorldCupKeys(existing, [{ key: "M-2022-64", date: "2022-12-18", home: "Argentina", away: "France" }]);
  assert.equal(merged[0].id, "m_3uGyGd");
});
