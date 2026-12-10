// Failing-first tests for GH #404 / VI-212:
//  - Sequential inferRounds() with future advance rounds (LaLiga J15 -> J23) & MatchdaySchedule shape support
//  - Finished / abandoned provisional match conventions (no "Direct" tab, no live dot, post-4.5h fallback window)
// Written strictly BEFORE implementation per AGENTS.md testing discipline.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { inferRounds, navMatch, navPosition, navRounds } from "../dashboard/frontend/src/services/match-nav.js";
import { matchdayGroups } from "../dashboard/frontend/src/services/competition-matchdays.js";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import * as liveClient from "../dashboard/frontend/src/services/live-client.js";
import { loadRemoteMatch } from "../dashboard/frontend/src/services/remote-match.js";
import { createResourceCache } from "../dashboard/frontend/src/services/resource-cache.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");

const TEAMS20 = Array.from({ length: 20 }, (_, i) => ({
  id: `t_${String(i + 1).padStart(6, "0")}`,
  name: `Club ${i + 1}`,
}));
const DAY = 86_400_000;
const START = Date.parse("2026-08-15T19:00:00Z");

/** 20-club double round robin: 38 rounds x 10 matches, 1 week apart. */
function laLigaSeason() {
  const ids = TEAMS20.map((_, i) => i);
  const firstHalf = [];
  let ring = ids.slice(1);
  for (let r = 0; r < 19; r++) {
    const order = [0, ...ring];
    const pairs = [];
    for (let i = 0; i < 10; i++) {
      pairs.push(r % 2 ? [order[19 - i], order[i]] : [order[i], order[19 - i]]);
    }
    firstHalf.push(pairs);
    ring = [ring.at(-1), ...ring.slice(0, -1)];
  }
  const all = [...firstHalf, ...firstHalf.map((pairs) => pairs.map(([h, a]) => [a, h]))];
  return all.flatMap((pairs, r) =>
    pairs.map(([h, a], i) => ({
      round: r + 1,
      h,
      a,
      t: START + r * 7 * DAY + Math.floor(i / 4) * DAY + (i % 4) * 7_200_000,
    })),
  );
}

/** Build LaLiga-like payload: J1..J14 full, J15 partial (4 named + 6 unnamed), J23 advance (2 named played Dec 2, 8 unnamed Feb 7). */
function laLigaWithAdvanceJ23({ disruptJ16 = false } = {}) {
  const base = laLigaSeason();
  const dec2 = START + 14 * 7 * DAY - 2 * DAY; // midweek between J14 and J15
  let j15Named = 0;
  let j23Advance = 0;
  if (disruptJ16) {
    // Move one J17 fixture into the middle of J16 so J16..J22 cannot be inferred cleanly.
    const m17 = base.find((m) => m.round === 17);
    m17.t = START + 15 * 7 * DAY + DAY + 3_600_000;
  }
  return base.map((m, i) => {
    const isAdvanceJ23 = m.round === 23 && j23Advance++ < 2;
    const isNamedJ15 = m.round === 15 && j15Named++ < 4;
    const done = m.round <= 14 || isNamedJ15 || isAdvanceJ23;
    const time = isAdvanceJ23 ? dec2 + j23Advance * 7_200_000 : m.t;
    return {
      id: `m_${String(i).padStart(6, "0")}`,
      date: new Date(time).toISOString().slice(0, 10),
      time_utc: new Date(time).toISOString(),
      status: done ? "finished" : "not_started",
      round_name: done ? String(m.round) : null,
      has_playoff: false,
      home_team: TEAMS20[m.h],
      away_team: TEAMS20[m.a],
      score_home: done ? 2 : null,
      score_away: done ? 1 : null,
      _round: m.round,
    };
  });
}

const toNav = (list) => ({
  matches: list.map(navMatch),
  rounds: Object.fromEntries(list.filter((r) => r.round_name).map((r) => [r.id, { name: r.round_name, playoff: false }])),
});
const placed = (groups) => Object.fromEntries(groups.flatMap((g) => g.matches.map((m) => [m.id, g.name])));
const truth = (list) => Object.fromEntries(list.map((r) => [r.id, String(r._round)]));

test("GH404-01: LaLiga with early-played J23 Supercopa matches reconstructs all 38 rounds (380/380) without J15->J23 jump or stolen J16 matches", () => {
  const list = laLigaWithAdvanceJ23();
  const groups = navRounds(toNav(list));
  assert.equal(groups.length, 38, `expected all 38 rounds, got ${groups.length} (${groups.map((g) => g.name).join(",")})`);
  assert.deepEqual(
    groups.map((g) => g.name),
    Array.from({ length: 38 }, (_, i) => String(i + 1)),
  );
  for (const g of groups) {
    assert.equal(g.matches.length, 10, `round ${g.name} must have 10 matches`);
    const teams = new Set(g.matches.flatMap((m) => [m.home.id, m.away.id]));
    assert.equal(teams.size, 20, `round ${g.name} must contain all 20 clubs once`);
  }
  assert.deepEqual(placed(groups), truth(list), "every single fixture must land in its exact true round");

  // Navigating on the first advance J23 match must have J22 as previous (never J15!) and another J23 match as next.
  const firstJ23 = list.find((r) => r._round === 23 && r.round_name === "23");
  const pos = navPosition(groups, firstJ23.id);
  assert.equal(pos.group.name, "23");
  assert.equal(placed(groups)[pos.previous.id], "22", "previous match before first J23 fixture must be in J22, never J15");
  assert.equal(placed(groups)[pos.next.id], "23", "next match must stay in J23");
});

test("GH404-02: disrupted J16 with future named J23 stops cleanly without letting J23 steal J16 fixtures", () => {
  const list = laLigaWithAdvanceJ23({ disruptJ16: true });
  const groups = navRounds(toNav(list));
  const j15 = groups.find((g) => g.name === "15");
  const j23 = groups.find((g) => g.name === "23");
  assert.equal(j15?.matches.length, 10, "J15 completes to 10 matches");
  assert.equal(j23?.matches.length, 2, "J23 must keep ONLY its 2 named matches and never steal from J16");
  const where = placed(groups);
  const real = truth(list);
  for (const [id, roundName] of Object.entries(where)) {
    assert.equal(roundName, real[id], `match ${id} wrongly placed in round ${roundName} (true ${real[id]})`);
  }
});

test("GH404-03: inferRounds supports raw API fixture rows (home_team/away_team/time_utc) as used by MatchdaySchedule", () => {
  const list = laLigaWithAdvanceJ23();
  const rounds = Object.fromEntries(list.filter((r) => r.round_name).map((r) => [r.id, { name: r.round_name, playoff: false }]));
  const rawGroups = matchdayGroups(list, rounds);
  const inferred = inferRounds(rawGroups);
  assert.equal(inferred.some((g) => g.key === "unknown"), false, "no unknown matches left on full LaLiga schedule");
  assert.equal(inferred.length, 38);
  assert.equal(inferred[14].name, "15");
  assert.equal(inferred[14].matches.length, 10);
  assert.equal(inferred[15].name, "16");
  assert.equal(inferred[15].matches.length, 10);
  assert.equal(inferred[22].name, "23");
  assert.equal(inferred[22].matches.length, 10);
});

test("GH404-05: liveMatchViews never shows Direct tab when live status is finished or abandoned", () => {
  const allViews = [
    ["overview", "match.tab.summary", "activity"],
    ["lineups", "match.tab.lineups", "pitch"],
    ["stats", "match.tab.stats", "filters"],
    ["analyses", "match.tab.analysis", "target"],
    ["standings", "match.tab.standings", "trophy"],
    ["context", "match.tab.preview", "calendar"],
  ];
  const liveView = ["live", "match.tab.live", "activity"];

  // In-play keeps "match.tab.live" (Direct)
  const inPlay = matchLive.liveMatchViews(
    { status: "in_play", families: { score: "live", events: "live", stats: "live" } },
    { status: "not_started" },
    liveView,
    allViews,
  );
  assert.deepEqual(inPlay[0], ["live", "match.tab.live", "activity"]);

  // Finished provisional (no core events yet): primary tab is Résumé ("match.tab.summary"), NOT Direct!
  const finProv = matchLive.liveMatchViews(
    { status: "finished", provisional: true, families: { score: "live", events: "live", stats: "live" } },
    { status: "not_started" },
    liveView,
    allViews,
  );
  assert.deepEqual(finProv.map(([k]) => k), ["live", "lineups", "standings", "context"]);
  assert.equal(finProv[0][1], "match.tab.summary", "provisional finished match must label primary tab Résumé, not Direct");
  assert.equal(finProv.some(([, label]) => label === "match.tab.live"), false);

  // Abandoned provisional: also Résumé, NOT Direct!
  const abanProv = matchLive.liveMatchViews(
    { status: "abandoned", families: { score: "live", events: "live", stats: "live" } },
    { status: "not_started" },
    liveView,
    allViews,
  );
  assert.equal(abanProv[0][1], "match.tab.summary");

  // Finished with core events already unlocked (overview already present as Résumé):
  // keeps PL-76 keys, avoids duplicate Résumé, and still never says Direct!
  const finEventsCore = matchLive.liveMatchViews(
    { status: "finished", families: { score: "live", events: "core", stats: "core" } },
    { status: "in_play" },
    liveView,
    allViews,
  );
  assert.deepEqual(finEventsCore.map(([k]) => k), ["live", "overview", "lineups", "stats", "analyses", "standings", "context"]);
  assert.equal(finEventsCore[0][1], "match.liveFeedTitle", "when overview already holds Résumé, live tab uses Fil du match (never Direct or duplicate Résumé)");
  assert.equal(finEventsCore.filter(([, label]) => label === "match.tab.summary").length, 1);
  assert.equal(finEventsCore.some(([, label]) => label === "match.tab.live"), false);
});

test("GH404-06: MatchLive omits live indicator dot when status is finished (tone=over) and keeps dot while in_play", async () => {
  const filename = path.join(root, "dashboard/frontend/src/components/MatchLive.jsx");
  const code = babel.transformSync(fs.readFileSync(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  const { resolveI18nStub } = await import("./support/render-component.mjs");
  const stubs = {
    react: React,
    "./UI.jsx": {
      Card: ({ title, action, children, ...rest }) => React.createElement("section", { "data-title": title, ...rest }, React.createElement("header", null, action), children),
      Empty: ({ children }) => React.createElement("p", null, children),
    },
    "./StatRows.jsx": { StatRows: () => null },
    "./MatchWinProbability.jsx": { __esModule: true, default: () => null },
    "./Icon.jsx": { __esModule: true, default: ({ name }) => React.createElement("i", { "data-icon": name }) },
    "../hooks/useMatchSection.js": { __esModule: true, default: () => ({ data: null }) },
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": {
      useMatchWinProbability: () => null,
      withLive: (a) => a,
      probabilityLines: () => null,
    },
    "../services/format.js": { number: (v) => String(v) },
    "./MatchLive.module.css": { __esModule: true, default: new Proxy({}, { get: (_, k) => String(k) }) },
  };
  vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename })(
    (name) => stubs[name] ?? resolveI18nStub(name) ?? assert.fail(`unexpected import ${name}`),
    mod,
    mod.exports,
    process,
  );
  const MatchLive = mod.exports.default;
  const match = { id: "m_11rrz2", home: { id: "t_h", name: "Man Utd" }, away: { id: "t_a", name: "Coventry" } };

  const finishedHtml = renderToStaticMarkup(
    React.createElement(MatchLive, {
      match,
      live: {
        match: "m_11rrz2",
        status: "finished",
        provisional: true,
        score: { home: 3, away: 0 },
        families: { score: "live", events: "live", stats: "live" },
        events: [],
        stats: [],
      },
      now: Date.parse("2026-12-05T19:35:00Z"),
    }),
  );
  assert.match(finishedHtml, /data-live-tone="over"/, "finished provisional MatchLive must expose data-live-tone=over");
  assert.doesNotMatch(finishedHtml, /<span class="state over"><i /, "finished MatchLive must NOT render live status dot beside Terminé");
  assert.doesNotMatch(finishedHtml, /data-match-broadcast/, "finished MatchLive must omit TV broadcasters");

  const inPlayHtml = renderToStaticMarkup(
    React.createElement(MatchLive, {
      match,
      live: {
        match: "m_11rrz2",
        status: "in_play",
        minute: 35,
        period: "first_half",
        updatedAt: "2026-12-05T15:35:00Z",
        freshAt: "2026-12-05T15:35:00Z",
        score: { home: 3, away: 0 },
        families: { score: "live", events: "live", stats: "live" },
        events: [],
        stats: [],
      },
      now: Date.parse("2026-12-05T15:35:10Z"),
    }),
  );
  assert.match(inPlayHtml, /data-live-tone="live"/);
  assert.match(inPlayHtml, /<span class="state live"><i /, "in-play MatchLive keeps its pulsing dot");
  assert.doesNotMatch(inPlayHtml, /data-match-broadcast/, "in-play MatchLive omits TV broadcast card (shown under scoreboard)");
  assert.match(inPlayHtml, /data-live-timeline-toggle/, "in-play MatchLive exposes timeline slide toggle button");
  assert.match(inPlayHtml, /data-timeline-open="false"/, "MatchLive opens with statistics full width and timeline closed");
});

test("GH404-07: isProvisionalFallbackWindow covers (KO+4.5h .. KO+72h] for non-terminal matches only", () => {
  assert.equal(typeof liveClient.isProvisionalFallbackWindow, "function", "live-client.js must export isProvisionalFallbackWindow");
  const ko = Date.parse("2026-12-05T15:00:00Z");
  const m = { id: "m_11rrz2", status: "not_started", timeUtc: "2026-12-05T15:00:00Z" };
  // Inside normal live window (4h29) -> false (handled by useLiveMatchState)
  assert.equal(liveClient.isProvisionalFallbackWindow(m, ko + 4.4 * 3600_000), false);
  // Boundary exactly at 4.5h -> still inside isLiveWindow, so fallback is false
  assert.equal(liveClient.isProvisionalFallbackWindow(m, ko + 4.5 * 3600_000), false);
  // Past 4.5h (e.g. 4h35 after kickoff) -> true!
  assert.equal(liveClient.isProvisionalFallbackWindow(m, ko + 4.5 * 3600_000 + 60_000), true);
  // At 72h -> still true
  assert.equal(liveClient.isProvisionalFallbackWindow(m, ko + 72 * 3600_000), true);
  // Past 72h -> false (DynamoDB TTL expired)
  assert.equal(liveClient.isProvisionalFallbackWindow(m, ko + 72 * 3600_000 + 1_000), false);
  // Already terminal in core -> false
  assert.equal(liveClient.isProvisionalFallbackWindow({ ...m, status: "finished" }, ko + 5 * 3600_000), false);
  assert.equal(liveClient.isProvisionalFallbackWindow({ ...m, status: "postponed" }, ko + 5 * 3600_000), false);
  // Invalid id -> false
  assert.equal(liveClient.isProvisionalFallbackWindow({ ...m, id: "cup_001" }, ko + 5 * 3600_000), false);
});

test("GH404-R2-1: historical middle gap never relabels later fixtures as the missing earlier round (Astra #4 / Fable #1)", () => {
  const mk = (id, h, a, day) => ({
    id,
    date: `2026-01-0${day}`,
    time_utc: `2026-01-0${day}T18:00:00Z`,
    status: day <= 3 ? "finished" : "not_started",
    home_team: { id: `t_${h}`, name: h },
    away_team: { id: `t_${a}`, name: a },
  });
  // 4 clubs: J1 complete (Jan 1), J2 omitted, J3 complete (Jan 3), J4 unnamed (Jan 4).
  const matches = [
    mk("m1", "A", "B", 1),
    mk("m2", "C", "D", 1),
    mk("m3", "A", "C", 3),
    mk("m4", "B", "D", 3),
    mk("m5", "A", "D", 4),
    mk("m6", "B", "C", 4),
  ];
  const rounds = { m1: { name: "1" }, m2: { name: "1" }, m3: { name: "3" }, m4: { name: "3" } };
  const groups = inferRounds(matchdayGroups(matches, rounds)).filter((g) => g.key !== "unknown");
  assert.deepEqual(
    groups.map((g) => [g.name, g.matches.map((m) => m.id)]),
    [
      ["1", ["m1", "m2"]],
      ["3", ["m3", "m4"]],
      ["4", ["m5", "m6"]],
    ],
    "Jan 4 fixtures must be labeled J4 after J3, NEVER mislabeled J2 before J3",
  );
});

test("GH404-R2-2: equivalent zero-padded numeric round labels ('02' and '2') merge without dropping fixtures (Astra #5)", () => {
  const rows = [
    ["1", "AB"], ["1", "CD"], ["1", "EF"],
    ["02", "AC"], ["2", "BE"], ["2", "DF"],
    ["", "AD"], ["", "BF"], ["", "CE"],
  ];
  const rounds = {};
  const matches = rows.map(([n, p], i) => {
    if (n) rounds[p] = { name: n };
    return { id: p, home: { id: p[0], name: p[0] }, away: { id: p[1], name: p[1] }, date: `2026-01-0${1 + Math.floor(i / 3)}` };
  });
  const groups = inferRounds(matchdayGroups(matches, rounds)).filter((g) => g.key !== "unknown");
  const total = groups.reduce((s, g) => s + g.matches.length, 0);
  assert.equal(total, 9, "all 9 fixtures must be preserved (AC must not be dropped)");
  assert.deepEqual(groups.find((g) => g.name === "2")?.matches.map((m) => m.id).sort(), ["AC", "BE", "DF"]);
});

test("GH404-R2-3: missing leading rounds do not block completing a later partial round (Astra #6)", () => {
  const matches = [
    { id: "m1", home: { id: "A" }, away: { id: "B" }, date: "2026-02-01" },
    { id: "m2", home: { id: "C" }, away: { id: "D" }, date: "2026-02-01" },
    { id: "m3", home: { id: "A" }, away: { id: "C" }, date: "2026-02-08" },
    { id: "m4", home: { id: "B" }, away: { id: "D" }, date: "2026-02-09" },
  ];
  const rounds = { m1: { name: "4" }, m2: { name: "4" }, m3: { name: "5" } };
  const groups = inferRounds(matchdayGroups(matches, rounds));
  assert.equal(groups.some((g) => g.key === "unknown"), false, "m4 must fill partial J5 instead of staying unknown");
  assert.deepEqual(groups.find((g) => g.name === "5")?.matches.map((m) => m.id), ["m3", "m4"]);
});

test("GH404-R2-4: in-progress named rounds above 2*(clubs-1) (e.g. 12-club 33-round league at J25) still complete (Fable #2)", () => {
  // 12 clubs -> 2*(12-1) = 22. Supply named J1..J24 complete + J25 partial (4/6 named, 2 unnamed).
  const clubs12 = Array.from({ length: 12 }, (_, i) => ({ id: `t_${i}`, name: `C${i}` }));
  const pairs = [];
  for (let i = 0; i < 6; i++) pairs.push([clubs12[i], clubs12[11 - i]]);
  const matches = [];
  const rounds = {};
  for (let r = 1; r <= 25; r++) {
    const t = START + r * 7 * DAY;
    pairs.forEach(([h, a], idx) => {
      const id = `m_s${r}_${idx}`;
      const isNamed = r <= 24 || idx < 4;
      matches.push({ id, date: new Date(t + idx * 3600_000).toISOString().slice(0, 10), timeUtc: new Date(t + idx * 3600_000).toISOString(), home: h, away: a });
      if (isNamed) rounds[id] = { name: String(r), playoff: false };
    });
  }
  const groups = inferRounds(matchdayGroups(matches, rounds));
  assert.equal(groups.some((g) => g.key === "unknown"), false, "J25's 2 upcoming matches must complete J25");
  assert.equal(groups.find((g) => g.name === "25")?.matches.length, 6);
});

test("GH404-R2-5: loadRemoteMatch preserves summaryState='pending' on partial core summaries without altering ready summaries (Astra P1)", async () => {
  const client = { normalizedRemote: (m) => m, request: async () => ({ data: {} }) };
  const pending = await loadRemoteMatch("m_p1", client, async () => ({
    data: { state: "pending", match: { id: "m_p1", status: "finished", stats: [], shots: [] } },
  }));
  assert.equal(pending.summaryState, "pending");

  const ready = await loadRemoteMatch("m_r1", client, async () => ({
    data: { state: "ready", match: { id: "m_r1", status: "finished", stats: [{ key: "x" }], shots: [] } },
  }));
  assert.equal(Object.hasOwn(ready, "summaryState"), false, "ready summaries keep exact existing shape");
});

test("GH404-R2-6: resource-cache forced seed updates mounted subscribers and persists refreshed summary across remounts (Fable #5)", () => {
  let clock = 1_000;
  const cache = createResourceCache({ now: () => clock });
  const seen = [];
  const unsub = cache.subscribe("summary:m_1", (snap) => seen.push(snap.value));
  cache.seed("summary:m_1", { id: "m_1", status: "not_started" }, { updatedAt: clock });
  assert.equal(cache.value("summary:m_1")?.status, "not_started");
  // Same timestamp without force does NOT overwrite; with force: true DOES overwrite and notify!
  cache.seed("summary:m_1", { id: "m_1", status: "finished" }, { updatedAt: clock });
  assert.equal(cache.value("summary:m_1")?.status, "not_started");
  cache.seed("summary:m_1", { id: "m_1", status: "finished" }, { updatedAt: clock, force: true });
  assert.equal(cache.value("summary:m_1")?.status, "finished");
  assert.equal(seen.at(-1)?.status, "finished");
  unsub();
});
