// Unit tests for pre-game preview insights helpers and RFC 5545 .ics export.
import test from "node:test";
import assert from "node:assert/strict";
import {
  computeMatchupModel,
  keyPlayerRows,
  lastSixSummary,
  verdictSummary,
} from "../dashboard/frontend/src/services/match-preview-insights.js";
import { buildMatchIcs, hasConfirmedKickoff } from "../dashboard/frontend/src/services/match-alerts.js";

test("computeMatchupModel ranks lanes with 50/30/20 weights and flags underused openings", () => {
  const matchup = {
    sampleMatches: 14,
    availableMetrics: ["gi", "xg"],
    attacking: {
      home: {
        matches: 14,
        total: 435,
        channels: {
          left: { actions: 147, share: 34 },
          centre: { actions: 86, share: 20 },
          right: { actions: 202, share: 46 },
        },
      },
      away: {
        matches: 14,
        total: 311,
        channels: {
          left: { actions: 130, share: 42 },
          centre: { actions: 62, share: 20 },
          right: { actions: 119, share: 38 },
        },
      },
    },
    defensive: {
      home: {
        matches: 14,
        gi: { LW: 0.07, CF: 0.36, RW: 0.14, CAM: 0.21, CDM: 0.29, CM: 0.0, LB: 0.29, CB: 0.14, RB: 0.07 },
        xg: { LW: 0.1, CF: 0.4, RW: 0.15, CAM: 0.2, CDM: 0.25, CM: 0.05, LB: 0.2, CB: 0.1, RB: 0.05 },
        xt: null,
      },
      away: {
        matches: 14,
        gi: { LW: 0.29, CF: 0.36, RW: 0.0, CAM: 0.36, CDM: 0.14, CM: 0.29, LB: 0.21, CB: 0.07, RB: 0.07 },
        xg: { LW: 0.31, CF: 0.39, RW: 0.04, CAM: 0.34, CDM: 0.16, CM: 0.25, LB: 0.2, CB: 0.09, RB: 0.08 },
        xt: null,
      },
    },
  };

  // Home attacking vs Away defending (Arsenal -> Bournemouth from validated maquette)
  const m = computeMatchupModel(matchup, "home", "gi");
  assert.ok(m);
  assert.equal(m.primaryLane.key, "right");
  assert.equal(m.primaryLane.status, "lock"); // RW=0.00 -> right corridor locked
  const leftLane = m.lanes.find((l) => l.key === "left");
  const centreLane = m.lanes.find((l) => l.key === "centre");
  assert.equal(leftLane.status, "open");
  assert.equal(leftLane.underused, false);
  assert.equal(centreLane.status, "open");
  assert.equal(centreLane.underused, true); // centre share is 20% < 25%
  assert.equal(m.aligned, false); // primary is right, top exposed is CF/CAM
  assert.deepEqual(
    m.top3.map((x) => x.slot),
    ["CF", "CAM", "LW"],
  );

  // Requesting unavailable 'xt' falls back safely to 'gi'
  const fallback = computeMatchupModel(matchup, "away", "xt");
  assert.equal(fallback.metric, "gi");
  assert.equal(fallback.attSide, "away");
  assert.equal(fallback.defSide, "home");
});

test("lastSixSummary computes clinical goals-minus-xG delta and withholds delta when xG missing", () => {
  const club = {
    forms: [
      { match: { id: "1", stats: [{ key: "expected_goals", home: 2.0, away: 0.5 }] }, side: "home", scoreFor: 1, scoreAgainst: 0 },
      { match: { id: "2", stats: [{ key: "expected_goals", home: 1.8, away: 1.0 }] }, side: "home", scoreFor: 2, scoreAgainst: 1 },
      { match: { id: "3", stats: [{ key: "expected_goals", home: 2.2, away: 0.8 }] }, side: "home", scoreFor: 1, scoreAgainst: 0 },
      { match: { id: "4", stats: [{ key: "expected_goals", home: 1.9, away: 0.7 }] }, side: "home", scoreFor: 1, scoreAgainst: 1 },
      { match: { id: "5", stats: [{ key: "expected_goals", home: 1.5, away: 0.9 }] }, side: "home", scoreFor: 2, scoreAgainst: 0 },
      { match: { id: "6", stats: [{ key: "expected_goals", home: 2.0, away: 1.1 }] }, side: "home", scoreFor: 1, scoreAgainst: 1 },
    ],
  };
  const s = lastSixSummary(club);
  assert.equal(s.matches, 6);
  assert.equal(s.goals, 8);
  assert.equal(s.xg, 11.4);
  assert.equal(s.delta, -3.4);

  // Without xG coverage, never fabricate 0
  const noXgClub = {
    forms: club.forms.map((f) => ({ ...f, match: { id: f.match.id, stats: [] } })),
  };
  const sNoXg = lastSixSummary(noXgClub);
  assert.equal(sNoXg.xg, null);
  assert.equal(sNoXg.delta, null);
});

test("verdictSummary classifies confidence levels and edge direction accurately", () => {
  const vMed = verdictSummary(
    { forecast: { home: 0.53, draw: 0.25, away: 0.22, homeGoals: 1.8, awayGoals: 1.1 } },
    "Arsenal",
    "Bournemouth",
    { home: { matches: 14 }, away: { matches: 14 } },
    null,
  );
  assert.equal(vMed.confidence, "medium");
  assert.equal(vMed.verdictKey, "homeEdge");
  assert.equal(vMed.xgEdge, 0.7);
  assert.equal(vMed.sampleMatches, 28);

  const vHigh = verdictSummary(
    { forecast: { home: 0.71, draw: 0.18, away: 0.11, homeGoals: 2.4, awayGoals: 0.6 } },
    "Arsenal",
    "Bournemouth",
    null,
    null,
  );
  assert.equal(vHigh.confidence, "high");
  assert.equal(vHigh.verdictKey, "homeStrong");

  const vEven = verdictSummary(
    { forecast: { home: 0.36, draw: 0.3, away: 0.34, homeGoals: 1.3, awayGoals: 1.25 } },
    "Arsenal",
    "Liverpool",
    null,
    null,
  );
  assert.equal(vEven.confidence, "low");
  assert.equal(vEven.verdictKey, "even");
});

test("buildMatchIcs emits valid RFC 5545 calendar event with selectable VALARM reminders", () => {
  const ics = buildMatchIcs(
    {
      id: "m_2FVfvL",
      timeUtc: "2026-12-12T15:00:00Z",
      home: { name: "Arsenal" },
      away: { name: "Bournemouth" },
      venue: { name: "Emirates Stadium, London" },
    },
    {
      alarms: [
        { minutesBefore: 60, label: "Compositions officielles" },
        { minutesBefore: 15, label: "Coup d'envoi" },
      ],
      description: "Premier League",
    },
  );
  assert.ok(ics);
  assert.match(ics, /^BEGIN:VCALENDAR\r\n/);
  assert.match(ics, /DTSTART:20261212T150000Z\r\n/);
  assert.match(ics, /DTEND:20261212T170000Z\r\n/);
  assert.match(ics, /SUMMARY:Arsenal – Bournemouth\r\n/);
  assert.match(ics, /LOCATION:Emirates Stadium\\, London\r\n/);
  assert.match(ics, /TRIGGER:-PT60M\r\n/);
  assert.match(ics, /TRIGGER:-PT15M\r\n/);
  assert.match(ics, /END:VCALENDAR\r\n$/);

  assert.equal(hasConfirmedKickoff({ timeUtc: "2026-12-12T15:00:00Z" }), true);
  assert.equal(hasConfirmedKickoff({ date: "2026-12-12" }), false);
  assert.equal(hasConfirmedKickoff({ timeUtc: "2026-12-12" }), false);

  // Date-only fixture (no confirmed kickoff): all-day VALUE=DATE event with ZERO kickoff-relative VALARMs
  const dateOnly = buildMatchIcs(
    {
      id: "m_dateonly",
      date: "2026-12-12",
      home: { name: "Arsenal" },
      away: { name: "Bournemouth" },
    },
    {
      alarms: [{ minutesBefore: 60, label: "Should be withheld" }],
    },
  );
  assert.ok(dateOnly);
  assert.match(dateOnly, /DTSTART;VALUE=DATE:20261212\r\n/);
  assert.match(dateOnly, /DTEND;VALUE=DATE:20261213\r\n/);
  assert.doesNotMatch(dateOnly, /T120000Z/);
  assert.doesNotMatch(dateOnly, /BEGIN:VALARM/);

  assert.equal(buildMatchIcs({ id: "m_none" }), null);
  assert.equal(buildMatchIcs({ id: "m_bad", date: "2026-02-31" }), null);
});

test("keyPlayerRows extracts role.label, uses covered minutes for fallback xGI/90, and respects side-keyed departures", () => {
  const match = {
    home: { id: "t_h", name: "Arsenal" },
    away: { id: "t_a", name: "Bournemouth" },
  };
  const clubs = {
    value: {
      season: "2026/2027",
      data: {
        playerScores: { p_1: 78, p_dep: 72, p_tr: 81 },
        appearances: [
          // Player 1: 1 covered match (90m, 0.8 xG, 0.2 xA) + 1 uncovered match (90m, null xG/xA) -> xGI/90 MUST be 1.00, not 0.50!
          { playerId: "p_1", teamId: "t_h", matchId: "m1", name: "Bukayo Saka", date: "2026-12-01", minutes: 90, positionId: 108, xg: 0.8, xa: 0.2, goals: 1, assists: 0, grade: 0.9 },
          { playerId: "p_1", teamId: "t_h", matchId: "m2", name: "Bukayo Saka", date: "2026-12-05", minutes: 90, positionId: 108, xg: null, xa: null, goals: 0, assists: 0, grade: 0.5 },
          // Departed player still in historical season appearances
          { playerId: "p_dep", teamId: "t_h", matchId: "m1", name: "Departed Mid", date: "2026-10-01", minutes: 90, positionId: 75, xg: 0.4, xa: 0.3, goals: 0, assists: 1, grade: 0.4 },
          // Player transferred mid-season from home (departed) to away (current)
          { playerId: "p_tr", teamId: "t_h", matchId: "m1", name: "Cross Club", date: "2026-09-15", minutes: 90, positionId: 105, xg: 0.5, xa: 0.1, goals: 1, assists: 0, grade: 0.7 },
          { playerId: "p_tr", teamId: "t_a", matchId: "m3", name: "Cross Club", date: "2026-12-01", minutes: 90, positionId: 105, xg: 0.6, xa: 0.2, goals: 1, assists: 1, grade: 0.8 },
        ],
      },
    },
    home: {
      id: "t_h",
      matches: 2,
      games: [
        { id: "m1", status: "finished" },
        { id: "m2", status: "finished" },
      ],
      forms: [{ match: { id: "m2" } }, { match: { id: "m1" } }],
    },
    away: {
      id: "t_a",
      matches: 1,
      games: [{ id: "m3", status: "finished" }],
      forms: [{ match: { id: "m3" } }],
    },
  };
  const insights = {
    players: {
      "home:p_dep": { side: "home", departed: true, probableRole: "departed", toScorePct: null, assistPct: null },
      "home:p_tr": { side: "home", departed: true, probableRole: "departed", toScorePct: null, assistPct: null },
      "away:p_tr": { side: "away", departed: false, probableRole: "starter", toScorePct: 24, assistPct: 11 },
    },
  };
  const rows = keyPlayerRows(match, clubs, null, insights);
  assert.equal(rows.length, 2);
  const homeRows = rows.filter((r) => r.side === "home");
  const awayRows = rows.filter((r) => r.side === "away");
  assert.deepEqual(homeRows.map((r) => r.id), ["p_1"]);
  assert.deepEqual(awayRows.map((r) => r.id), ["p_tr"]);
  assert.equal(typeof homeRows[0].position, "string");
  assert.notEqual(homeRows[0].position, "[object Object]");
  assert.equal(homeRows[0].xgiPer90, 1.0);
  assert.equal(awayRows[0].toScorePct, 24);
  assert.equal(awayRows[0].assistPct, 11);
});
