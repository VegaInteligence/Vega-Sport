// VI-30 (docs/calculs/09-audit-2026-11/FAILURE_MODES_VI30.md, written before the code): a table row's `sides` (each
// side's own FK: the team's public id and its crest reference, or null) reach the list's two existing Media slots and
// the bracket; names never choose an image; a national-team cup keeps its flags.
import test from "node:test";
import assert from "node:assert/strict";
import { normalizeSupplementalCup, numberedCupRounds } from "../dashboard/frontend/src/services/cup-matches.js";
import { combineCupLegs } from "../dashboard/frontend/src/services/knockout-bracket.js";

const ref = (byte) => `https://media.vega.invalid/sha256/${byte.repeat(32)}.png`;
const side = (id, byte) => ({ id, image_url: byte ? ref(byte) : null });
const result = (home, away, score, sides, extra = {}) => ({ gw: "1", date: "2026-08-01", home, away, ft_home: String(score[0]), ft_away: String(score[1]), ...(sides && { sides }), ...extra });

test("V1/V2/V3: a side's id and crest are copied from its own row, and only when given", () => {
  const [both, partial, none, noCrest] = normalizeSupplementalCup([
    result("Brickfield", "Llanuwchllyn", [5, 1], { home: side("t_v0003688", "16"), away: side("t_v0003689", "6b") }),
    result("Atus Velden", "A. Klagenfurt", [1, 2], { away: side("t_v0000002", "aa") }),
    result("Deutschlandsberger", "Amstetten", [1, 1], undefined),
    result("Hull", "Coventry", [2, 0], { home: side("t_v0000003", null), away: side("t_v0000004", null) }),
  ], []);
  assert.deepEqual([both.homeTeamId, both.homeImage, both.awayTeamId, both.awayImage], ["t_v0003688", ref("16"), "t_v0003689", ref("6b")]);
  assert.deepEqual([partial.home, partial.homeTeamId, partial.homeImage, partial.awayTeamId, partial.awayImage], ["Atus Velden", undefined, undefined, "t_v0000002", ref("aa")]);
  for (const key of ["homeTeamId", "awayTeamId", "homeImage", "awayImage"]) assert.equal(key in none, false, key);
  assert.deepEqual([noCrest.homeTeamId, noCrest.homeImage, noCrest.awayImage], ["t_v0000003", undefined, undefined]);
});

test("V4: two clubs spelled alike keep their own rows' images; a malformed side is ignored", () => {
  const rows = normalizeSupplementalCup(
    [result("Ipswich", "Sunderland", [2, 1], { home: side("t_v1", null), away: side("t_v0000010", null) })],
    [{ gw: "2", date: "2026-11-21", home: "Aston Villa", away: "Sunderland", sides: { home: side("t_v2", null), away: side("t_v0009402", "2b") } },
     { gw: "2", date: "2026-11-22", home: "X", away: "Y", sides: { home: { id: 7, image_url: ref("cc") }, away: { id: "t_v3", image_url: 42 } } }],
  );
  const [first, twin, odd] = rows;
  assert.equal(first.awayImage, undefined);
  assert.deepEqual([twin.awayTeamId, twin.awayImage], ["t_v0009402", ref("2b")]);
  assert.deepEqual([odd.homeTeamId, odd.homeImage, odd.awayTeamId, odd.awayImage], [undefined, undefined, "t_v3", undefined]);
  assert.equal(twin.status, "scheduled");
});

test("V11: two legs combined keep the first leg's sides, in the displayed order", () => {
  // A two-legged semi-final (the round's name as the source gives it), the second leg reversed.
  const legs = normalizeSupplementalCup([
    result("A", "B", [1, 0], { home: side("t_a", "0a"), away: side("t_b", "0b") }, { gw: "5", date: "2027-01-10", round_name: "Semi-finals" }),
    result("B", "A", [2, 2], { home: side("t_b", "0b"), away: side("t_a", "0a") }, { gw: "6", date: "2027-01-17", round_name: "Semi-finals" }),
  ], []);
  const [tie] = combineCupLegs(numberedCupRounds(legs));
  assert.deepEqual([tie.home, tie.homeImage, tie.away, tie.awayImage], ["A", ref("0a"), "B", ref("0b")]);
  assert.deepEqual(tie.legs.map((l) => l.score), [[1, 0], [2, 2]]);
});
