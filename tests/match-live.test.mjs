// Live match feed grouping and presentation (dashboard/frontend/src/services/match-live.js).
//
// Stage 1C failure modes and expected outcomes (written before the implementation):
//  M1 Plain 91'–105' events without period (minute=95, minuteAdded=null, period=null) during extra time
//     were filed under regular and rendered BELOW the "Prolongation" divider in newest-first order,
//     also skewing the start-of-ET 90' score → classified into extra when inExtra is true, rendered
//     ABOVE "Prolongation", and excluded from the "Prolongation" divider's 90' score.
//  M2 Second-half stoppage time 90+4' (minute=90, minuteAdded=4, period=null) during ET must stay in
//     regular (BELOW "Prolongation") and count toward the "Prolongation" divider's 90' score.
//  M3 Plain 93' (minute=93, minuteAdded=null, period=null) in a regular 90-minute match (inExtra=false)
//     must stay in regular with NO spurious "Prolongation" divider.
//  M4 Explicit period="second_half" at 95' during ET must stay in regular (BELOW "Prolongation") and
//     sort before explicit period="extra_time" events (e.g. 92' extra_time) so running scores stay coherent.
//  M5 First-ET-half stoppage 105+2' (minute=105, minuteAdded=2, period=null) during ET must go in extra
//     (ABOVE "Prolongation").
//  M6 inExtra inference: true when live.period is "extra_time" or "penalties", OR any event has
//     period === "extra_time", OR any event has period == null && minute > 105 (e.g., finished AET match
//     whose feed omitted period — both a 95' period=null and a 108' period=null event go in extra);
//     false when only minute <= 105 null-period events exist and live.period is not ET/penalties.
//  M7 liveEvents() return object shape stays backward-compatible (exact 13 keys, no extra fields).
import test from "node:test";
import assert from "node:assert/strict";
import {
  cleanLivePlayerName,
  liveEvents,
  liveEventsToLineupEvents,
  liveFeed,
  liveInsights,
  liveRunning,
  liveScorers,
  liveShootout,
  liveStatGroups,
  liveStatRows,
  liveStatus,
} from "../dashboard/frontend/src/services/match-live.js";

const MATCH = {
  id: "m_live01",
  home: { id: "t_home01", name: "Paris" },
  away: { id: "t_away01", name: "Lyon" },
};
const NAMES = new Map([
  ["p_h1", "Buteur Home"],
  ["p_a1", "Buteur Away"],
  ["p_h2", "Passeur Home"],
]);

const ev = (seq, extra) => ({
  seq,
  revision: seq,
  type: "goal",
  minute: 10,
  minuteAdded: null,
  period: null,
  teamId: MATCH.home.id,
  player: null,
  relatedPlayer: null,
  playerName: null,
  cancelled: false,
  ...extra,
});

const baseLive = (overrides = {}) => ({
  match: MATCH.id,
  revision: 10,
  status: "in_play",
  provisional: false,
  minute: 98,
  minuteAdded: null,
  period: "extra_time",
  score: { home: 1, away: 2 },
  families: { score: "live", events: "live", stats: "live" },
  events: [],
  stats: [],
  ...overrides,
});

test("M1 & M2: during ET, 90+4' stays below Prolongation (counts in 90' score) while plain 95' renders above Prolongation", () => {
  const live = baseLive({
    period: "extra_time",
    minute: 98,
    score: { home: 1, away: 2 },
    events: [
      ev(1, { minute: 25, period: "first_half", teamId: MATCH.home.id, playerName: "A" }),
      ev(2, { minute: 90, minuteAdded: 4, period: null, teamId: MATCH.away.id, playerName: "B" }),
      ev(3, { minute: 95, minuteAdded: null, period: null, teamId: MATCH.away.id, playerName: "C" }),
    ],
  });
  const feed = liveFeed(live, MATCH, NAMES);
  const idx95 = feed.findIndex((r) => r.seq === 3);
  const idxEt = feed.findIndex((r) => r.marker === "extra_time");
  const idx904 = feed.findIndex((r) => r.seq === 2);
  const idxHt = feed.findIndex((r) => r.marker === "half_time");
  const idx25 = feed.findIndex((r) => r.seq === 1);
  const idxKo = feed.findIndex((r) => r.marker === "kickoff");

  assert.ok(idx95 >= 0 && idxEt > idx95, `plain 95' (${idx95}) must render ABOVE Prolongation (${idxEt}) in newest-first order`);
  assert.ok(idx904 > idxEt, `90+4' (${idx904}) must render BELOW Prolongation (${idxEt}) in newest-first order`);
  assert.ok(idxHt > idx904 && idx25 > idxHt && idxKo > idx25, "half-time, first-half goal, and kickoff stay ordered");
  assert.equal(feed[idxEt].label, "Prolongation");
  assert.equal(feed[idxEt].score, "1–1", "Prolongation divider shows exact 90' score (including 90+4', excluding 95')");
  assert.equal(feed[idx95].score, "1–2", "95' ET goal carries cumulative 1–2 score");
  assert.equal(feed[idx904].minute, "90+4’");
  assert.equal(feed[idx95].minute, "95’");
});

test("M3: plain 93' without period in a regular 90-minute match stays in regular with NO spurious Prolongation divider", () => {
  for (const period of ["second_half", null]) {
    const live = baseLive({
      status: "in_play",
      period,
      minute: 94,
      score: { home: 2, away: 1 },
      events: [
        ev(1, { minute: 30, teamId: MATCH.home.id, playerName: "A" }),
        ev(2, { minute: 60, teamId: MATCH.away.id, playerName: "B" }),
        ev(3, { minute: 93, minuteAdded: null, period: null, teamId: MATCH.home.id, playerName: "C" }),
      ],
    });
    const feed = liveFeed(live, MATCH, NAMES);
    assert.equal(feed.some((r) => r.marker === "extra_time"), false, `period=${period}: must not show Prolongation`);
    assert.equal(feed[0].seq, 3, "93' is the newest row");
    assert.equal(feed[0].score, "2–1");
  }
});

test("M4: explicit period='second_half' at 95' during ET stays in regular below Prolongation and precedes 92' extra_time", () => {
  const live = baseLive({
    period: "extra_time",
    minute: 96,
    score: { home: 1, away: 2 },
    events: [
      ev(1, { minute: 95, minuteAdded: null, period: "second_half", teamId: MATCH.home.id, playerName: "Stoppage" }),
      ev(2, { minute: 92, minuteAdded: null, period: "extra_time", teamId: MATCH.away.id, playerName: "ET1" }),
      ev(3, { minute: 95, minuteAdded: null, period: null, teamId: MATCH.away.id, playerName: "ET2" }),
    ],
  });
  const feed = liveFeed(live, MATCH, NAMES);
  const idxEt2 = feed.findIndex((r) => r.seq === 3);
  const idxEt1 = feed.findIndex((r) => r.seq === 2);
  const idxMarker = feed.findIndex((r) => r.marker === "extra_time");
  const idxSecondHalf95 = feed.findIndex((r) => r.seq === 1);

  assert.ok(idxEt2 >= 0 && idxEt1 > idxEt2 && idxMarker > idxEt1, "both ET goals render above Prolongation");
  assert.ok(idxSecondHalf95 > idxMarker, "explicit second_half 95' renders below Prolongation");
  assert.equal(feed[idxMarker].score, "1–0", "90' score includes explicit second_half 95' only");
  assert.equal(feed[idxEt1].score, "1–1");
  assert.equal(feed[idxEt2].score, "1–2");

  // Transitivity check across all 6 permutations of [95' second_half, 93' null, 92' extra_time] during ET:
  // 95' second_half MUST always precede 92' extra_time, which MUST precede 93' null-in-ET!
  const triple = [
    ev(1, { minute: 95, period: "second_half", teamId: MATCH.home.id, playerName: "SH95" }),
    ev(2, { minute: 92, period: "extra_time", teamId: MATCH.away.id, playerName: "ET92" }),
    ev(3, { minute: 93, period: null, teamId: MATCH.away.id, playerName: "ET93" }),
  ];
  const perms = [
    [0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0],
  ];
  for (const p of perms) {
    const f = liveFeed(baseLive({ period: "extra_time", events: p.map((i) => triple[i]) }), MATCH, NAMES);
    const seqs = f.filter((r) => !r.marker).map((r) => [r.seq, r.score]);
    assert.deepEqual(seqs, [[3, "1–2"], [2, "1–1"], [1, "1–0"]], `permutation ${p.join(",")}`);
    assert.equal(f.find((r) => r.marker === "extra_time")?.score, "1–0");
  }
});

test("M5: 105+2' (minute=105, minuteAdded=2, period=null) during ET goes in extra above Prolongation", () => {
  const live = baseLive({
    status: "half_time",
    period: "extra_time",
    minute: 105,
    minuteAdded: 2,
    score: { home: 2, away: 1 },
    events: [
      ev(1, { minute: 80, period: "second_half", teamId: MATCH.home.id, playerName: "H1" }),
      ev(2, { minute: 88, period: "second_half", teamId: MATCH.away.id, playerName: "A1" }),
      ev(3, { minute: 105, minuteAdded: 2, period: null, teamId: MATCH.home.id, playerName: "H2" }),
    ],
  });
  const feed = liveFeed(live, MATCH, NAMES);
  const idx105 = feed.findIndex((r) => r.seq === 3);
  const idxMarker = feed.findIndex((r) => r.marker === "extra_time");
  assert.ok(idx105 >= 0 && idxMarker > idx105, "105+2' renders above Prolongation");
  assert.equal(feed[idx105].minute, "105+2’");
  assert.equal(feed[idxMarker].score, "1–1");
});

test("M6: inExtra inferred from null-period event > 105', explicit extra_time event, or penalties period", () => {
  // Finished AET match with live.period = null and a 108' null-period event -> both 95' and 108' go in extra!
  const finishedAet = baseLive({
    status: "finished",
    period: null,
    minute: 120,
    score: { home: 2, away: 1 },
    events: [
      ev(1, { minute: 70, period: null, teamId: MATCH.home.id, playerName: "H70" }),
      ev(2, { minute: 90, minuteAdded: 3, period: null, teamId: MATCH.away.id, playerName: "A90+3" }),
      ev(3, { minute: 95, period: null, teamId: MATCH.home.id, playerName: "H95" }),
      ev(4, { minute: 108, type: "yellow_card", period: null, teamId: MATCH.away.id, playerName: "Card108" }),
    ],
  });
  const feed = liveFeed(finishedAet, MATCH, NAMES);
  const idxFt = feed.findIndex((r) => r.marker === "full_time");
  const idx108 = feed.findIndex((r) => r.seq === 4);
  const idx95 = feed.findIndex((r) => r.seq === 3);
  const idxEt = feed.findIndex((r) => r.marker === "extra_time");
  const idx903 = feed.findIndex((r) => r.seq === 2);
  assert.ok(idxFt === 0 && idx108 > idxFt && idx95 > idx108 && idxEt > idx95 && idx903 > idxEt);
  assert.equal(feed[idxEt].score, "1–1");

  // Direct penalties with live.period === "penalties" and a plain 95' goal -> 95' in extra above Prolongation.
  const pens = baseLive({
    status: "in_play",
    period: "penalties",
    minute: 120,
    score: { home: 1, away: 1 },
    events: [
      ev(1, { minute: 95, period: null, teamId: MATCH.home.id, playerName: "H95" }),
      ev(2, { minute: 110, period: "extra_time", teamId: MATCH.away.id, playerName: "A110" }),
      ev(3, { minute: 120, type: "penalty_goal", period: "penalties", teamId: MATCH.home.id, playerName: "Pen1" }),
    ],
  });
  const penFeed = liveFeed(pens, MATCH, NAMES);
  const pPen = penFeed.findIndex((r) => r.marker === "penalties");
  const p110 = penFeed.findIndex((r) => r.seq === 2);
  const p95 = penFeed.findIndex((r) => r.seq === 1);
  const pEt = penFeed.findIndex((r) => r.marker === "extra_time");
  assert.ok(pPen === 0 && p110 > pPen && p95 > p110 && pEt > p95);
  assert.equal(penFeed[pEt].score, "0–0");
  assert.equal(penFeed[pPen].score, "1–1");
  assert.deepEqual(liveShootout(pens, MATCH, NAMES)?.score, "1–0");
});

test("M7: liveEvents() keeps exact backward-compatible 13-key shape and helpers remain intact", () => {
  const live = baseLive({
    period: "extra_time",
    events: [
      ev(1, { minute: 95, period: null, teamId: MATCH.home.id, player: "p_h1", relatedPlayer: "p_h2" }),
      ev(2, { minute: 97, period: null, teamId: MATCH.away.id, player: "p_a1", cancelled: true }),
    ],
    stats: [
      { teamId: MATCH.home.id, possessionPct: 58, totalShots: 12, shotsOnTarget: 5, corners: 6, fouls: 9 },
      { teamId: MATCH.away.id, possessionPct: 42, totalShots: 8, shotsOnTarget: 3, corners: 4, fouls: 11 },
    ],
  });
  const events = liveEvents(live, MATCH, NAMES);
  assert.equal(events.length, 2);
  assert.deepEqual(
    Object.keys(events[0]),
    ["seq", "type", "side", "minute", "firstHalf", "period", "label", "name", "player", "detail", "cancelled", "goal", "score"],
  );
  assert.equal(events[0].name, "Buteur Home");
  assert.equal(events[0].detail, "Passe de Passeur Home");
  assert.equal(events[1].cancelled, true);
  assert.equal(events[1].score, null);
  assert.equal(liveRunning(live), true);
  assert.equal(liveStatus(live)?.period, "Prolongation");
  assert.equal(liveScorers(live, MATCH, NAMES).home.length, 1);
  assert.equal(liveScorers(live, MATCH, NAMES).away.length, 0);
  assert.equal(liveStatRows(live, MATCH)?.length, 5);
});

test("M8: TBD / placeholder scorer and assist names are stripped to null across live events, scorers, shootout and lineups", () => {
  for (const bad of ["TBD", "tbd", "T.B.D.", "TBC", "TBA", "To be decided", "Unknown", "Unknown Player", "N/A", "—", "-", "?", "  "]) {
    assert.equal(cleanLivePlayerName(bad), null, `expected placeholder ${JSON.stringify(bad)} -> null`);
  }
  for (const ok of ["Na", "Jo", "Son", "K. Mbappé", "T. Bakayoko", "Bradley Barcola"]) {
    assert.equal(cleanLivePlayerName(ok), ok, `expected real name ${JSON.stringify(ok)} preserved`);
  }

  const live = baseLive({
    period: "first_half",
    minute: 31,
    score: { home: 2, away: 0 },
    events: [
      ev(1, { minute: 18, period: "first_half", teamId: MATCH.home.id, playerName: "TBD", relatedPlayerName: "Assist by TBD" }),
      ev(2, { minute: 27, period: "first_half", teamId: MATCH.home.id, player: "p_h1", playerName: "tbd", relatedPlayerName: "Ousmane Dembélé" }),
      ev(3, { minute: 30, period: "penalties", type: "penalty_goal", teamId: MATCH.home.id, playerName: "TBD" }),
    ],
  });
  const events = liveEvents(live, MATCH, NAMES);
  assert.equal(events[0].name, null, "anonymous TBD goal has null name so UI shows 'But' only");
  assert.equal(events[0].detail, null, "'Assist by TBD' must not produce 'Passe de TBD'");
  assert.equal(events[1].name, "Buteur Home", "TBD playerName falls back to known lineup player name when player id exists");
  assert.equal(events[1].detail, "Passe de Ousmane Dembélé");

  const scorers = liveScorers(live, MATCH, NAMES);
  assert.equal(scorers.home[0].name, "But", "liveScorers falls back to 'But' instead of 'TBD'");
  assert.equal(scorers.home[1].name, "Buteur Home");

  const shootout = liveShootout(live, MATCH, NAMES);
  assert.equal(shootout.home[0].name, null, "shootout kick with TBD name becomes null");

  const lineupEvents = liveEventsToLineupEvents(live);
  assert.equal(lineupEvents.length, 1);
  assert.equal(lineupEvents[0].player.name, null, "liveEventsToLineupEvents strips TBD playerName");
});

test("M9: liveStatGroups splits Possession hero + Attack vs Play groups, and liveInsights derives non-duplicate live metrics", () => {
  const live = baseLive({
    period: "second_half",
    minute: 67,
    score: { home: 2, away: 1 },
    events: [
      ev(1, { minute: 22, type: "goal", period: "first_half", teamId: MATCH.home.id, playerName: "Barcola" }),
      ev(2, { minute: 64, type: "substitution", period: "second_half", teamId: MATCH.home.id, playerName: "Doué", relatedPlayerName: "Barcola" }),
      ev(3, { minute: 65, type: "yellow_card", period: "second_half", teamId: MATCH.away.id, playerName: "Cherki" }),
    ],
    stats: [
      {
        teamId: MATCH.home.id,
        possessionPct: 61, xg: 1.85, totalShots: 14, shotsOnTarget: 6, shotsInsideBox: 9,
        bigChances: 3, keeperSaves: 2, corners: 6, passes: 412, accuratePasses: 365, fouls: 8, yellowCards: 1, redCards: 0,
      },
      {
        teamId: MATCH.away.id,
        possessionPct: 39, xg: 0.72, totalShots: 7, shotsOnTarget: 3, shotsInsideBox: 4,
        bigChances: 1, keeperSaves: 4, corners: 3, passes: 268, accuratePasses: 215, fouls: 12, yellowCards: 2, redCards: 0,
      },
    ],
  });
  const rows = liveStatRows(live, MATCH);
  const { possession, groups } = liveStatGroups(rows);
  assert.equal(possession?.key, "BallPossesion");
  assert.deepEqual(groups.map((g) => g.key), ["attack", "play"]);
  assert.ok(groups[0].rows.some((r) => r.key === "expected_goals"));
  assert.ok(groups[1].rows.some((r) => r.key === "passes"));

  const chart = {
    start: { home: 0.334, draw: 0.334, away: 0.332 },
    end: { home: 0.664, draw: 0.168, away: 0.168 },
    goals: [
      { minute: 22, side: "home", label: "1–0", from: 0.33, to: 0.55 },
      { minute: 60, side: "home", label: "2–1", from: 0.42, to: 0.66 },
    ],
  };
  const lineups = { home: { formation: "4-2-3-1" }, away: { formation: "3-4-2-1" } };
  const insights = liveInsights(live, MATCH, { chart, lineups });
  assert.deepEqual(insights.probShift, { home: 33, away: -16 });
  assert.deepEqual(insights.turningPoint, { minute: 60, side: "home", label: "2–1", deltaPct: 24 });
  assert.deepEqual(insights.efficiency.map((e) => e.key), ["xgPerShot", "finishing", "shotAccuracy", "passAccuracy"]);
  assert.equal(Math.round(insights.efficiency[0].home * 100) / 100, 0.13);
  assert.equal(Math.round(insights.efficiency[1].home * 100) / 100, 0.15);
  assert.equal(insights.efficiency[2].home, 43);
  assert.equal(insights.efficiency[3].home, 89);
  assert.deepEqual(insights.subs, { home: 1, away: 0 });
  assert.deepEqual(insights.cards, { home: { yellow: 1, red: 0 }, away: { yellow: 2, red: 0 } });
  assert.deepEqual(insights.formations, { home: "4-2-3-1", away: "3-4-2-1" });

  // Zero-shots / empty stats safety: never divides by zero or emits NaN.
  const emptyStatsInsights = liveInsights(
    baseLive({
      score: { home: 0, away: 0 },
      events: [],
      stats: [
        { teamId: MATCH.home.id, totalShots: 0, shotsOnTarget: 0, xg: 0, passes: 0, accuratePasses: 0 },
        { teamId: MATCH.away.id, totalShots: 0, shotsOnTarget: 0, xg: 0, passes: 0, accuratePasses: 0 },
      ],
    }),
    MATCH,
  );
  assert.deepEqual(emptyStatsInsights.efficiency.map((e) => e.key), ["finishing"]);
  assert.equal(emptyStatsInsights.efficiency[0].home, 0);
});
