// Red-before-code frontend tests for GH #417 / VI-217:
// - PL-79 / R2: live & core suspended handling (clock freeze, calm pause state, partial score preserved)
// - PL-80: live shootout penalties in live-client, match-live, and UI consumers
// - PL-81: live statusReason labels (postponed -> Reporté, canceled -> Annulé, awarded -> Forfait)
// - CLK-1: effectiveLiveMinute never rewinds stoppage time (93' -> 90')
// - TL-1: liveFeed never fabricates Mi-temps 0–0 or Fin du match 0–0
import { test } from "node:test";
import assert from "node:assert/strict";
import { applyLive } from "../dashboard/frontend/src/services/live-client.js";
import {
  effectiveLiveMinute,
  liveFeed,
  liveShootout,
  liveStatus,
  liveTickState,
} from "../dashboard/frontend/src/services/match-live.js";
import { fixtureState } from "../dashboard/frontend/src/services/calendar-week.js";
import { withLive, liveForecast } from "../dashboard/frontend/src/services/forecasts.js";
import { inferRounds, navMatch, navRounds } from "../dashboard/frontend/src/services/match-nav.js";
import { upcomingClubMatches } from "../dashboard/frontend/src/services/club-analysis.js";
import { ahead } from "../dashboard/frontend/src/services/home-upcoming.js";
import { localizeLiveLabel, localizeLiveStatus } from "../dashboard/frontend/src/i18n/details-client.js";
import enMessages from "../dashboard/frontend/src/i18n/messages/en.js";

const T0 = Date.parse("2026-12-05T20:00:00Z");

test("CLK-1: effectiveLiveMinute does not jump backward from 93' to 90' and freezes when suspended", () => {
  const stoppage = {
    status: "in_play",
    period: "second_half",
    minute: 93,
    minuteAdded: null,
    updatedAt: new Date(T0).toISOString(),
    freshAt: new Date(T0).toISOString(),
  };
  const after1m = effectiveLiveMinute(stoppage, T0 + 60_000, { minMinute: 93 });
  assert.equal(after1m.minute, 93, "93' must never rewind to 90' after 60 s");

  const suspended = {
    status: "in_play",
    suspended: true,
    period: null,
    minute: 57,
    minuteAdded: null,
    updatedAt: new Date(T0).toISOString(),
    freshAt: new Date(T0).toISOString(),
  };
  const after5m = effectiveLiveMinute(suspended, T0 + 300_000);
  assert.equal(after5m.minute, 57, "suspended match clock must freeze at 57'");
});

test("PL-79/PL-80/PL-81: applyLive applies suspended, statusReason, and penalties from WS deltas (including explicit clears)", () => {
  const base = {
    match: "m_1", revision: 1, status: "in_play", minute: 57, period: "second_half",
    score: { home: 1, away: 1 }, suspended: false, statusReason: null, penalties: null,
    events: [], stats: [], families: { score: "live", events: "live", stats: "live" },
  };
  const s2 = applyLive(base, {
    match: "m_1", revision: 2,
    state: { status: "in_play", suspended: true, minute: 57, period: null, home_score: 1, away_score: 1 },
  });
  assert.equal(s2.suspended, true);

  const s3 = applyLive(s2, {
    match: "m_1", revision: 3,
    state: { status: "in_play", suspended: false, minute: 120, period: "penalties", home_score: 1, away_score: 1, home_penalty_score: 0, away_penalty_score: 2 },
  });
  assert.equal(s3.suspended, false);
  assert.deepEqual(s3.penalties, { home: 0, away: 2 });

  const s4 = applyLive(s3, {
    match: "m_1", revision: 4,
    state: { status: "abandoned", status_reason: "postponed", suspended: false, home_score: null, away_score: null, home_penalty_score: null, away_penalty_score: null },
  });
  assert.equal(s4.statusReason, "postponed");
  assert.equal(s4.penalties, null);
});

test("PL-79/PL-80/PL-81: liveStatus, liveTickState, and liveShootout reflect suspended, statusReason, and penalties", () => {
  const t = (k) =>
    ({
      "common.live": "En direct",
      "common.finished": "Terminé",
      "common.abandoned": "Arrêté",
      "common.halfTime": "MT",
      "common.penaltiesShort": "TAB",
      "calendar.postponed": "Reporté",
      "calendar.canceled": "Annulé",
      "calendar.awarded": "Forfait",
      "calendar.suspended": "Interrompu",
      "calendar.abandoned": "Interrompu",
    }[k] || k);

  const suspLive = {
    status: "in_play", suspended: true, minute: 57, score: { home: 1, away: 2 },
    families: { score: "live" }, updatedAt: new Date(T0).toISOString(), freshAt: new Date(T0).toISOString(),
  };
  const st = liveStatus(suspLive, T0 + 180_000);
  assert.equal(st.tone, "pause");
  assert.match(st.label, /Interrompu/);
  assert.equal(st.clock, "57’");

  const tick = liveTickState(suspLive, { isLive: true, t, now: T0 + 180_000 });
  assert.equal(tick.tone, "pause");
  assert.equal(tick.clock, "57’");
  assert.deepEqual(tick.scores, [1, 2]);

  const postLive = {
    status: "abandoned", statusReason: "postponed", score: { home: null, away: null }, families: { score: "live" },
  };
  assert.equal(liveStatus(postLive, T0).clock, "Reporté");
  assert.equal(liveTickState(postLive, { isLive: true, t, now: T0 }).clock, "Reporté");

  const pensLive = {
    status: "in_play", period: "penalties", minute: 120,
    score: { home: 1, away: 1 }, penalties: { home: 0, away: 2 },
    events: [], families: { score: "live" },
    updatedAt: new Date(T0).toISOString(), freshAt: new Date(T0).toISOString(),
  };
  const shoot = liveShootout(pensLive, { home: { id: "t_h" }, away: { id: "t_a" } });
  assert.ok(shoot, "liveShootout must render from authoritative live.penalties even without kick events");
  assert.equal(shoot.score, "0–2");
  const pensTick = liveTickState(pensLive, { isLive: true, t, now: T0 });
  assert.deepEqual(pensTick.penalties, [0, 2]);
});

test("TL-1: liveFeed never fabricates Mi-temps 0–0 or Fin du match 0–0", () => {
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const htNoEvents = {
    status: "half_time", minute: 45, score: { home: 2, away: 1 }, events: [],
    families: { score: "live" },
  };
  const htRows = liveFeed(htNoEvents, match);
  const htMarker = htRows.find((r) => r.marker === "half_time");
  assert.equal(htMarker?.score, "2–1", "half-time marker must use authoritative 2–1, never fabricate 0–0");

  const finUnknownScore = {
    status: "finished", minute: 90, score: { home: null, away: null }, events: [],
    families: { score: "live" },
  };
  const finRows = liveFeed(finUnknownScore, match);
  const finMarker = finRows.find((r) => r.marker === "full_time");
  assert.equal(finMarker?.score ?? null, null, "finished marker with null score must omit score, never fabricate 0–0");
});

test("R2: calendar-week fixtureState classifies core suspended fixture as suspended (not upcoming)", () => {
  const coreSusp = { id: "m_v0801483", status: "suspended", date: "2026-12-09", score_home: 1, score_away: 2 };
  assert.equal(fixtureState(coreSusp, null, T0), "suspended");
});

test("Round-2 frontend regressions: i18n suspended/awarded/timeline, liveFeed unattributed goal, forecasts.withLive penalties, club & home suspended", () => {
  const tEn = (k) => enMessages[k] || k;
  const tdEn = (k) =>
    ({
      "match.live.matchAbandoned": "Match abandoned",
      "match.live.abandoned": "Abandoned",
      "match.shootoutTitle": "Penalties",
    }[k] || k);

  // Astra #15: English localization distinguishes Suspended vs Abandoned and Awarded vs Finished, and translates timeline markers
  const suspEn = localizeLiveStatus(
    liveStatus({ status: "in_play", suspended: true, minute: 57, score: { home: 1, away: 2 }, families: { score: "live" } }, T0),
    tEn,
    tdEn,
  );
  assert.equal(suspEn.label, "Suspended · 57’");
  assert.equal(suspEn.clock, "57’");
  assert.equal(suspEn.period, "Suspended");

  const awardEn = localizeLiveStatus(
    liveStatus({ status: "abandoned", statusReason: "awarded", score: { home: 3, away: 0 }, families: { score: "live" } }, T0),
    tEn,
    tdEn,
  );
  assert.equal(awardEn.label, "Awarded");
  assert.equal(localizeLiveLabel("Reporté", tEn, tdEn), "Postponed");
  assert.equal(localizeLiveLabel("Annulé", tEn, tdEn), "Canceled");
  assert.equal(localizeLiveLabel("Forfait", tEn, tdEn), "Awarded");

  // Astra #14: unattributed goal in liveFeed must NOT fabricate 0–0 on the goal or half-time marker
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const unattrFeed = liveFeed(
    {
      status: "in_play", period: "second_half", minute: 60,
      score: { home: 1, away: 0 }, families: { score: "live" },
      events: [{ seq: 1, type: "goal", minute: 25, period: "first_half", teamId: "t_other", cancelled: false }],
    },
    match,
  );
  const goalRow = unattrFeed.find((r) => r.seq === 1);
  const htRow = unattrFeed.find((r) => r.marker === "half_time");
  assert.equal(goalRow?.score ?? null, null, "unattributed goal must not show 0–0");
  assert.equal(htRow?.score ?? null, null, "half-time marker must omit score when events do not match live.score");

  // Astra #12: forecasts.withLive prefers authoritative live.penalties even when kick events are absent
  const baseAnswer = {
    status: "not_started",
    rates: { home: 1.2, away: 1.1 },
    inplay: { profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.9, behind: 1.1 },
    rho: 0,
  };
  const liveNoKicks = {
    status: "in_play", period: "penalties", minute: 120,
    score: { home: 0, away: 0 }, penalties: { home: 3, away: 2 },
    events: [], families: { score: "live", events: "live" },
  };
  const wf = withLive(baseAnswer, liveNoKicks, match);
  assert.equal(wf.extraTime, true);
  assert.deepEqual(wf.penalties, [3, 2]);

  // Astra #11: upcomingClubMatches retains core suspended match while home-upcoming ahead() excludes suspended
  const clubGames = [
    { id: "m_v0801483", status: "suspended", timeUtc: "2026-12-05T10:00:00Z", date: "2026-12-05" },
  ];
  assert.equal(upcomingClubMatches({ games: clubGames }, T0).length, 1);
  assert.equal(ahead({ time: T0 + 3600_000, fixture: { status: "suspended" } }, T0), false);
});

test("Codex PR review regressions: ET halftime marker, ET minute-90 odds, and inferRounds gap continuation", () => {
  // 1) PR #420: extra-time halftime break (105') MUST keep first-half event tally (0–0), not stamp 2–1 on Mi-temps!
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const etHtFeed = liveFeed(
    {
      status: "half_time",
      period: "extra_time",
      minute: 105,
      score: { home: 2, away: 1 },
      families: { score: "live", events: "live" },
      events: [
        { seq: 1, type: "goal", minute: 60, period: "second_half", teamId: "t_h", cancelled: false },
        { seq: 2, type: "goal", minute: 75, period: "second_half", teamId: "t_a", cancelled: false },
        { seq: 3, type: "goal", minute: 98, period: "extra_time", teamId: "t_h", cancelled: false },
      ],
    },
    match,
  );
  const htRow = etHtFeed.find((r) => r.marker === "half_time");
  assert.equal(htRow?.score, "0–0", "ET halftime must preserve first-half 0–0 tally on Mi-temps");

  // 2) PR #400: extra-time kickoff (status=in_play, period=extra_time, minute=90) must match break probability (no 47% -> 85% jump)
  const baseFc = { home: 0.4, draw: 0.25, away: 0.35 };
  const rates = { home: 1.5, away: 1.5 };
  const model = { profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.9, behind: 1.1, rho: 0 };
  const atBreak = liveForecast(baseFc, rates, { status: "half_time", period: "extra_time", minute: 90, score: { home: 1, away: 1 } }, model);
  const atEt90 = liveForecast(baseFc, rates, { status: "in_play", period: "extra_time", minute: 90, score: { home: 1, away: 1 } }, model);
  assert.equal(atEt90.isLive, true);
  assert.ok(Math.abs(atEt90.draw - atBreak.draw) < 0.01, `ET minute 90 draw ${atEt90.draw} should match break ${atBreak.draw}`);

  // 3) PR #407: inferRounds continues past an unfillable historical gap (J2 missing) to complete later named J3,
  // while still refusing to steal an earlier-round orphan or feed an out-of-order advance round.
  const mkRow = (id, h, a, round, iso) => ({
    id,
    round_name: round,
    has_playoff: false,
    time_utc: iso,
    date: iso.slice(0, 10),
    status: round ? "finished" : "not_started",
    home_team: { id: h, name: h },
    away_team: { id: a, name: a },
    score_home: round ? 1 : null,
    score_away: round ? 0 : null,
  });
  const toNav = (list) => ({
    matches: list.map(navMatch),
    rounds: Object.fromEntries(list.filter((r) => r.round_name).map((r) => [r.id, { name: r.round_name, playoff: false }])),
  });
  const gapRounds = navRounds(toNav([
    mkRow("m1", "c1", "c2", "1", "2026-08-01T15:00:00Z"),
    mkRow("m2", "c3", "c4", "1", "2026-08-01T17:00:00Z"),
    mkRow("m3", "c1", "c3", "3", "2026-08-15T15:00:00Z"),
    mkRow("m4", "c2", "c4", null, "2026-08-15T17:00:00Z"),
  ]));
  const r3 = gapRounds.find((g) => g.name === "3");
  assert.equal(r3?.matches.length, 2, "later named J3 must receive its unnamed counterpart even when J2 is absent");

  // Adversarial guard: an earlier J2 orphan (Aug 8, >5d before partial J3 Aug 15) must NOT be stolen into J3.
  const orphanRounds = navRounds(toNav([
    mkRow("m1", "c1", "c2", "1", "2026-08-01T15:00:00Z"),
    mkRow("m2", "c3", "c4", "1", "2026-08-01T17:00:00Z"),
    mkRow("m2_orphan", "c2", "c4", null, "2026-08-08T15:00:00Z"),
    mkRow("m3", "c1", "c3", "3", "2026-08-15T15:00:00Z"),
  ]));
  assert.equal(orphanRounds.find((g) => g.name === "3")?.matches.length, 1, "J3 must not steal an earlier J2 fixture");
});
