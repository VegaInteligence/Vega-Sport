// Live score and match clock on « En direct » cards in the Overview (« Vue d'ensemble ») ticker (GH #386 / VI-204).
// Written FIRST (RED before implementation) per AGENTS.md testing discipline.
//
// Failure modes and expected outcomes:
//  L1 Active in_play live feed (`minute`, `minuteAdded`, finite `score.{home,away}`) -> `data-live-tone="live"`,
//     pulsing live dot (`.home-tick-dot`), clock (`67’`, `90+2’`), tabular scores (`<b>2</b>`, `<b>1</b>`),
//     no `.is-lost`, pre-match forecast preserved in foot, and match link opens `matchHref` (results/live view).
//  L2 Half-time (`status: "half_time"`, finite score) -> `data-live-tone="pause"`, static gold dot,
//     localized « Mi-temps », scores displayed, no `.is-lost`.
//  L3 Penalties (`period: "penalties"`, finite score) -> `data-live-tone="live"`, live dot, localized « TAB » / « PEN »,
//     scores displayed.
//  L4 Missing / unavailable / scheduled / null-score feed (`null`, `status: "scheduled"`, `score: null`,
//     `score: { home: null, away: null }`) -> `data-live-tone="live"`, pulsing dot, « En direct » (or clock),
//     NEVER a fake `0–0` and NEVER stale `fixture.score_home` (`<b>` absent), no `.is-lost`.
//  L5 Provisional end (`status: "finished"` or `status: "abandoned"`, including when `families.score === "core"`
//     before `/api/read/home` refreshes) -> `data-live-tone="over"`, NO dot, « Terminé » / « Arrêté », scores if finite,
//     and `.is-lost` on the losing side for `finished` (never on draws or `abandoned`).
//  L6 Upcoming tick (`m.tick === "upcoming"`) -> calls `useLiveMatch(id, false)`, zero `data-live-tone`, zero dot,
//     kick-off time, zero `<b>` score, keeps `fixtureHref`.
import test from "node:test";
import assert from "node:assert/strict";
import { liveTickState } from "../dashboard/frontend/src/services/match-live.js";
import fr from "../dashboard/frontend/src/i18n/messages/fr.js";
import en from "../dashboard/frontend/src/i18n/messages/en.js";
import es from "../dashboard/frontend/src/i18n/messages/es.js";

const makeT = (dict) => (key, params = {}) =>
  String(dict[key] || key).replace(/\{(\w+)\}/g, (_, k) => String(params[k] ?? ""));

// Pure state-mapping tests (L1..L6 + i18n)
test("L1-L6 liveTickState pure state mapping across all live, pause, fallback, over, and upcoming states", () => {
  const tFr = makeT(fr);
  const tEn = makeT(en);
  const tEs = makeT(es);
  assert.equal(typeof liveTickState, "function", "match-live.js must export liveTickState");

  // L1: in_play with minute + added time + score
  const s1 = liveTickState(
    { status: "in_play", period: "second_half", minute: 90, minuteAdded: 2, score: { home: 2, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s1, { tone: "live", showDot: true, clock: "90+2’", scores: [2, 1], isOver: false });

  // L2: half_time with score (FR + EN + ES)
  const s2Fr = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s2Fr, { tone: "pause", showDot: true, clock: "Mi-temps", scores: [1, 1], isOver: false });
  const s2En = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tEn },
  );
  assert.deepEqual(s2En, { tone: "pause", showDot: true, clock: "HT", scores: [1, 1], isOver: false });
  const s2Es = liveTickState(
    { status: "half_time", minute: 45, score: { home: 1, away: 1 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tEs },
  );
  assert.deepEqual(s2Es, { tone: "pause", showDot: true, clock: "Descanso", scores: [1, 1], isOver: false });

  // L3: penalties
  const s3 = liveTickState(
    { status: "in_play", period: "penalties", minute: 120, score: { home: 2, away: 2 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(s3, { tone: "live", showDot: true, clock: "TAB", scores: [2, 2], isOver: false });

  // L4: null / scheduled / null-score fallback (NEVER fake 0-0)
  for (const bad of [
    null,
    undefined,
    { status: "scheduled", score: { home: 0, away: 0 } },
    { status: "in_play", minute: null, score: null },
  ]) {
    const sf = liveTickState(bad, { isLive: true, kickoffText: "21:00", t: tFr });
    assert.deepEqual(sf, { tone: "live", showDot: true, clock: "En direct", scores: null, isOver: false });
  }
  const sNoScore = liveTickState(
    { status: "in_play", minute: 12, score: { home: null, away: null } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sNoScore, { tone: "live", showDot: true, clock: "12’", scores: null, isOver: false });

  // L5: finished (provisional & core takeover) and abandoned
  for (const fam of ["live", "core"]) {
    const sFin = liveTickState(
      { status: "finished", score: { home: 3, away: 1 }, families: { score: fam } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    );
    assert.deepEqual(sFin, { tone: "over", showDot: false, clock: "Terminé", scores: [3, 1], isOver: true });
  }
  const sAb = liveTickState(
    { status: "abandoned", score: { home: 1, away: 0 }, families: { score: "live" } },
    { isLive: true, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sAb, { tone: "over", showDot: false, clock: "Arrêté", scores: [1, 0], isOver: false });

  // L6: upcoming
  const sUp = liveTickState(
    { status: "in_play", minute: 10, score: { home: 1, away: 0 } },
    { isLive: false, kickoffText: "21:00", t: tFr },
  );
  assert.deepEqual(sUp, { tone: null, showDot: false, clock: "21:00", scores: null, isOver: false });

  // L7 (Auditor R1 P1-2): genuine 0-0, terminal states with core takeover / null score, suspended, and malformed numbers
  assert.deepEqual(
    liveTickState(
      { status: "in_play", minute: 0, minuteAdded: 0, score: { home: 0, away: 0 }, families: { score: "live" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "live", showDot: true, clock: "0’", scores: [0, 0], isOver: false },
  );
  assert.deepEqual(
    liveTickState(
      { status: "finished", score: null, families: { score: "core" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "over", showDot: false, clock: "Terminé", scores: null, isOver: true },
  );
  assert.deepEqual(
    liveTickState(
      { status: "abandoned", score: { home: 1, away: 0 }, families: { score: "core" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "over", showDot: false, clock: "Arrêté", scores: [1, 0], isOver: false },
  );
  assert.deepEqual(
    liveTickState(
      { status: "suspended", minute: 62, score: { home: 1, away: 0 }, families: { score: "live" } },
      { isLive: true, kickoffText: "21:00", t: tFr },
    ),
    { tone: "pause", showDot: true, clock: "62’", scores: [1, 0], isOver: false },
  );
  for (const badMin of [NaN, -5, "", "67", 45.5]) {
    assert.deepEqual(
      liveTickState(
        { status: "in_play", minute: badMin, score: { home: 1, away: 0 } },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ),
      { tone: "live", showDot: true, clock: "En direct", scores: [1, 0], isOver: false },
    );
  }
  for (const badAdd of [-2, "0", 1.5, NaN]) {
    assert.equal(
      liveTickState(
        { status: "in_play", minute: 45, minuteAdded: badAdd, score: { home: 1, away: 0 } },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ).clock,
      "45’",
    );
  }
  for (const badScore of [{ home: -1, away: 2 }, { home: 1.5, away: 2 }, { home: "2", away: 1 }, { home: 1, away: null }]) {
    assert.equal(
      liveTickState(
        { status: "in_play", minute: 20, score: badScore },
        { isLive: true, kickoffText: "21:00", t: tFr },
      ).scores,
      null,
    );
  }
});
