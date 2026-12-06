// Failing-first tests for GH #432 / VI-223:
// - GH432-6: weekly matchweek grouping (Tuesday 12:00 UTC cut matching backend/vega/rounds.py)
//   for all round-less competitions (MLS, Women's Super League, Allsvenskan, FA Cup, etc.)
// - GH432-1 / GH432-5: CompetitionStandings passes &season= and SIMPLE_LEAGUES includes plain single-table leagues
import test from "node:test";
import assert from "node:assert/strict";
import {
  defaultMatchday,
  matchdayGroups,
  withNextMatchday,
  withWeeklyMatchdays,
} from "../dashboard/frontend/src/services/competition-matchdays.js";
import { navMatch, navPosition, navRounds } from "../dashboard/frontend/src/services/match-nav.js";
import { SIMPLE_LEAGUES } from "../dashboard/frontend/src/services/competition-standings.js";
import { localizeMatchdaySummary, localizeRoundLabel } from "../dashboard/frontend/src/i18n/details-client.js";
import frDetails from "../dashboard/frontend/src/i18n/details-fr.js";

const makeTd = (dict) => (key, vars = {}) => {
  let s = dict[key] ?? key;
  for (const [k, v] of Object.entries(vars)) s = s.replaceAll(`{${k}}`, String(v));
  return s;
};

test("GH432-6: withWeeklyMatchdays partitions round-less MLS fixtures by Tuesday 12:00 UTC matchweeks", async () => {
  const mlsMatches = [
    // Week 1: Tue 2026-02-17 12:00Z -> Tue 2026-02-24 12:00Z (includes US Sun night / Mon UTC)
    { id: "m1", date: "2026-02-21", time_utc: "2026-02-21T19:30:00Z", status: "finished", round_name: null, home_team: { id: "t1", name: "Cincinnati" }, away_team: { id: "t2", name: "Atlanta" } },
    { id: "m2", date: "2026-02-23", time_utc: "2026-02-23T02:15:00Z", status: "finished", round_name: null, home_team: { id: "t3", name: "LAFC" }, away_team: { id: "t4", name: "Inter Miami" } },
    // Boundary check: Tue 2026-02-24 11:59Z stays in Week 1 (2026-02-17); Tue 2026-02-24 12:00Z starts Week 2 (2026-02-24)
    { id: "m3", date: "2026-02-24", time_utc: "2026-02-24T11:59:00Z", status: "finished", round_name: null, home_team: { id: "t5", name: "Dallas" }, away_team: { id: "t6", name: "Toronto" } },
    { id: "m4", date: "2026-02-24", time_utc: "2026-02-24T12:00:00Z", status: "finished", round_name: null, home_team: { id: "t1", name: "Cincinnati" }, away_team: { id: "t3", name: "LAFC" } },
    // Week 2 weekend
    { id: "m5", date: "2026-03-01", time_utc: "2026-03-01T00:30:00Z", status: "not_started", round_name: null, home_team: { id: "t2", name: "Atlanta" }, away_team: { id: "t4", name: "Inter Miami" } },
  ];

  const raw = matchdayGroups(mlsMatches, {});
  assert.equal(raw.length, 1);
  assert.equal(raw[0].key, "unknown", "raw matchdayGroups contract must remain unchanged");

  const weekly = withWeeklyMatchdays(withNextMatchday(raw));
  assert.equal(weekly.length, 2, "must create 2 distinct weekly matchweeks instead of 'Journée non renseignée'");
  assert.deepEqual(weekly.map((g) => g.key), ["week:2026-02-17", "week:2026-02-24"]);
  assert.deepEqual(weekly.map((g) => g.label), ["Semaine du 17/02/2026", "Semaine du 24/02/2026"]);
  assert.deepEqual(weekly[0].matches.map((m) => m.id), ["m1", "m2", "m3"]);
  assert.deepEqual(weekly[1].matches.map((m) => m.id), ["m4", "m5"]);
  assert.equal(weekly.some((g) => g.key === "unknown"), false);

  // Verify existing i18n localizes weekly labels & matchday summary cleanly in both FR and EN (no getDateFormatter ReferenceError!)
  assert.match(localizeRoundLabel(weekly[0].label, makeTd(frDetails), "fr-FR"), /^Semaine du 17/);
  assert.match(localizeRoundLabel(weekly[0].label, makeTd({ "comp.round.weekOf": "Week of {date}" }), "en-US"), /^Week of Feb 17, 2026/);
  const summaryFr = localizeMatchdaySummary(weekly[0], makeTd(frDetails), "fr-FR");
  assert.match(summaryFr, /21.*24.*3/);
  const summaryEn = localizeMatchdaySummary(
    weekly[0],
    makeTd({ "match.matchesPlayed_other": "{count} matches played" }),
    "en-US",
  );
  assert.match(summaryEn, /Feb 21.*Feb 24.*3 matches played/);

  // Verify defaultMatchday picks the latest finished week cleanly
  assert.equal(defaultMatchday(weekly, "finished"), "week:2026-02-24");
});

test("GH432-6: withWeeklyMatchdays leaves leagues with named rounds untouched and keeps undated matches in unknown", () => {
  // Mixed league (named + unnamed): must NOT replace unknown with weeks
  const mixed = matchdayGroups(
    [
      { id: "a", date: "2026-10-01", time_utc: "2026-10-01T18:00:00Z", status: "finished" },
      { id: "b", date: "2026-10-08", time_utc: "2026-10-08T18:00:00Z", status: "not_started" },
    ],
    { a: { name: "1" } },
  );
  const out = withWeeklyMatchdays(mixed);
  assert.deepEqual(out.map((g) => g.key), ["regular:1", "unknown"]);

  // Round-less league with one undated match: dated matches get weeks, undated stays in unknown
  const withUndated = withWeeklyMatchdays(
    matchdayGroups(
      [
        { id: "d1", date: "2026-03-07", time_utc: "2026-03-07T19:00:00Z", status: "finished" },
        { id: "u1", date: null, time_utc: null, status: "not_started" },
      ],
      {},
    ),
  );
  assert.deepEqual(withUndated.map((g) => g.key), ["week:2026-03-03", "unknown"]);
  assert.deepEqual(withUndated[1].matches.map((m) => m.id), ["u1"]);
});

test("GH432-6: navRounds provides weekly navigation ribbon for round-less competitions like MLS", () => {
  const rows = [
    { id: "m1", date: "2026-11-29", time_utc: "2026-11-29T20:00:00Z", status: "finished", round_name: null, home_team: { id: "t1", name: "A" }, away_team: { id: "t2", name: "B" }, score_home: 2, score_away: 1 },
    { id: "m2", date: "2026-12-03", time_utc: "2026-12-03T04:00:00Z", status: "finished", round_name: null, home_team: { id: "t3", name: "C" }, away_team: { id: "t4", name: "D" }, score_home: 3, score_away: 1 },
    { id: "m3", date: "2026-12-06", time_utc: "2026-12-06T20:00:00Z", status: "not_started", round_name: null, home_team: { id: "t1", name: "A" }, away_team: { id: "t3", name: "C" } },
  ];
  const groups = navRounds({ matches: rows.map(navMatch), rounds: {} });
  assert.equal(groups.length, 2, "MLS match nav must produce weekly groups instead of empty []");
  assert.deepEqual(groups.map((g) => g.key), ["week:2026-11-24", "week:2026-12-01"]);
  const pos = navPosition(groups, "m2");
  assert.equal(pos.group.key, "week:2026-12-01");
  assert.equal(pos.previous.id, "m1");
  assert.equal(pos.next.id, "m3");
});

test("GH432-6: withWeeklyMatchdays places Tuesday date-only and shared unset-midnight matches in the exact same week as navRounds", () => {
  const dateOnly = withWeeklyMatchdays(
    matchdayGroups(
      [
        { id: "d1", date: "2026-02-24", time_utc: null, status: "not_started" },
        { id: "d2", date: "2026-02-25", time_utc: null, status: "not_started" },
      ],
      {},
    ),
  );
  assert.deepEqual(dateOnly.map((g) => g.key), ["week:2026-02-24"]);
  assert.deepEqual(dateOnly[0].matches.map((m) => m.id), ["d1", "d2"]);

  // 5+ fixtures sharing Tuesday midnight UTC (PitchAPI unset-time placeholder) must land in week:2026-02-24 on BOTH Competition & Match pages
  const sharedMidnight = Array.from({ length: 5 }, (_, i) => ({
    id: `um${i + 1}`,
    date: "2026-02-24",
    time_utc: "2026-02-24T00:00:00Z",
    status: "not_started",
    round_name: null,
    home_team: { id: `th${i}`, name: `Home ${i}` },
    away_team: { id: `ta${i}`, name: `Away ${i}` },
  }));
  const compWeeks = withWeeklyMatchdays(matchdayGroups(sharedMidnight, {}));
  const navWeeks = navRounds({ matches: sharedMidnight.map(navMatch), rounds: {} });
  assert.deepEqual(compWeeks.map((g) => g.key), ["week:2026-02-24"]);
  assert.deepEqual(navWeeks.map((g) => g.key), ["week:2026-02-24"]);
});

test("GH432-5: SIMPLE_LEAGUES covers verified pure single-table leagues while excluding conference/split/playoff leagues", () => {
  for (const id of ["l_3wr44B", "l_0Lpz1f", "l_0aEfof", "l_1D8Xrl", "l_0uqFK8", "l_1XsMdH", "l_1eJSA7", "l_214sqK", "l_2Mh0jT", "l_2tFk9k", "l_4auCPk"]) {
    assert.ok(SIMPLE_LEAGUES.has(id), `pure single-table league ${id} should be in SIMPLE_LEAGUES`);
  }
  // Conference / split / intra-league playoff leagues MUST stay excluded from SIMPLE_LEAGUES
  for (const id of ["l_0eg6C9", "l_3yVUAO", "l_3v84VE", "l_1dmt9H", "l_1xXulJ", "l_3Ci5Cg", "l_45VZuL", "l_4MPd7x", "l_3qUkB8", "l_1pQOHK"]) {
    assert.ok(!SIMPLE_LEAGUES.has(id), `conference/split/playoff league ${id} must NOT be in SIMPLE_LEAGUES`);
  }
});
