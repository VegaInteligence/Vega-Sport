// The match page while live (doc "Live"): the feed's goals and cards and its team
// statistics until PitchAPI has them, then nothing more from the feed.
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import * as matchLive from "../dashboard/frontend/src/services/match-live.js";
import { resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core"),
  preset = requireLocal("next/dist/compiled/babel/preset-react"),
  commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");

test("the match page compiles with its live timeline and statistics", async () => {
  const source = await fs.readFile(path.join(root, "dashboard/frontend/src/components/MatchDetail.jsx"), "utf8");
  const out = babel.transformSync(source, { filename: "MatchDetail.jsx", babelrc: false, configFile: false, presets: [[preset, { runtime: "automatic" }]] });
  assert.match(out.code, /scoreboard-live-events/);
});

test("the feed's goals and cards and its statistics, until core has them", async () => {
  // The two pure helpers, read out of the component file (it imports the whole site).
  const source = await fs.readFile(path.join(root, "dashboard/frontend/src/components/MatchDetail.jsx"), "utf8");
  const block = source.slice(source.indexOf("const LIVE_EVENTS = {"), source.indexOf("function LiveTimeline("));
  const number = (v) => String(v);
  const { liveTimeline, liveTeamStats } = new Function("number", block.replace(/export function/g, "function") + "return { liveTimeline, liveTeamStats };")(number);
  const match = { home: { id: "t_home01" }, away: { id: "t_away01" } };
  const live = {
    families: { score: "live", events: "live", stats: "live" },
    events: [
      { seq: 1, type: "goal", teamId: "t_home01", cancelled: false },
      { seq: 2, type: "substitution", teamId: "t_home01" },
      { seq: 3, type: "goal", teamId: "t_away01", cancelled: true },
      { seq: 4, type: "red_card", teamId: "t_away01" },
    ],
    stats: [
      { teamId: "t_home01", possessionPct: 58, totalShots: 9, shotsOnTarget: 4 },
      { teamId: "t_away01", possessionPct: 42, totalShots: 5, shotsOnTarget: 1 },
    ],
  };
  assert.deepEqual(liveTimeline(live).map((e) => e.seq), [1, 3, 4]); // no substitutions
  assert.deepEqual(liveTeamStats(live, match).map((s) => [s.label, s.home, s.away]), [
    ["Possession", "58 %", "42 %"], ["Tirs", "9", "5"], ["Tirs cadrés", "4", "1"],
  ]);
  assert.equal(liveTeamStats({ ...live, stats: live.stats.slice(0, 1) }, match), null); // both teams or nothing
  const core = { ...live, families: { score: "core", events: "core", stats: "core" } };
  assert.deepEqual([liveTimeline(core), liveTeamStats(core, match)], [[], null]);
});

test("MatchLive prioritizes full-width stats, collapsible slide timeline, 3/4 win-prob + 1/4 insights, no TV broadcast card, and hides TBD scorer names", async () => {
  const filename = path.join(root, "dashboard/frontend/src/components/MatchLive.jsx");
  const code = babel.transformSync(await fs.readFile(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  const h = React.createElement;
  const probChart = {
    start: { home: 0.334, draw: 0.334, away: 0.332 },
    end: { home: 0.664, draw: 0.168, away: 0.168 },
    goals: [{ minute: 60, side: "home", label: "2–1", from: 0.42, to: 0.66 }],
  };
  const stubs = {
    react: React,
    "./UI.jsx": {
      Card: ({ title, action, children, ...rest }) =>
        h("section", { "data-card-title": title, ...rest }, h("header", null, action), children),
      Empty: ({ children }) => h("p", null, children),
    },
    "./StatRows.jsx": {
      StatRows: ({ possession, groups, wide }) =>
        h("div", {
          "data-stat-rows": "",
          "data-wide": String(wide),
          "data-has-poss": String(Boolean(possession)),
          "data-groups": (groups || []).map((g) => g.key).join(","),
        }),
    },
    "./MatchWinProbability.jsx": {
      __esModule: true,
      default: () => h("div", { "data-stub-winprob": "" }),
    },
    "./Icon.jsx": {
      __esModule: true,
      default: ({ name }) => h("i", { "data-icon": name }),
    },
    "../hooks/useMatchSection.js": {
      __esModule: true,
      default: () => ({
        data: {
          home: { formation: "4-2-3-1", starters: [], subs: [] },
          away: { formation: "3-4-2-1", starters: [], subs: [] },
        },
      }),
    },
    "../services/match-live.js": matchLive,
    "../services/forecasts.js": {
      useMatchWinProbability: () => ({ stub: true }),
      withLive: (a) => a,
      probabilityLines: () => probChart,
    },
    "../services/format.js": {
      number: (v, d = 0) => Number(v).toFixed(d).replace(".", ","),
    },
    "./MatchLive.module.css": {
      __esModule: true,
      default: new Proxy({}, { get: (_, k) => String(k) }),
    },
  };
  vm.runInThisContext("(function(require,module,exports,process){" + code + "\n})", { filename })(
    (name) => stubs[name] ?? resolveI18nStub(name) ?? assert.fail(`unexpected import ${name}`),
    mod,
    mod.exports,
    process,
  );
  const MatchLive = mod.exports.default;
  const match = {
    id: "m_live02",
    home: { id: "t_h", name: "PSG", formation: "4-2-3-1" },
    away: { id: "t_a", name: "OL", formation: "3-4-2-1" },
  };
  const live = {
    match: "m_live02",
    status: "in_play",
    minute: 67,
    period: "second_half",
    updatedAt: "2026-12-07T18:00:00Z",
    freshAt: "2026-12-07T18:00:00Z",
    score: { home: 2, away: 1 },
    families: { score: "live", events: "live", stats: "live" },
    events: [
      { seq: 1, type: "goal", minute: 22, period: "first_half", teamId: "t_h", playerName: "TBD", relatedPlayerName: "Assist by TBD", cancelled: false },
      { seq: 2, type: "goal", minute: 60, period: "second_half", teamId: "t_h", playerName: "Ousmane Dembélé", cancelled: false },
      { seq: 3, type: "substitution", minute: 64, period: "second_half", teamId: "t_h", playerName: "Désiré Doué", relatedPlayerName: "Bradley Barcola", cancelled: false },
    ],
    stats: [
      { teamId: "t_h", possessionPct: 61, xg: 1.85, totalShots: 14, shotsOnTarget: 6, passes: 412, accuratePasses: 365, corners: 6, fouls: 8, yellowCards: 1, redCards: 0 },
      { teamId: "t_a", possessionPct: 39, xg: 0.72, totalShots: 7, shotsOnTarget: 3, passes: 268, accuratePasses: 215, corners: 3, fouls: 12, yellowCards: 2, redCards: 0 },
    ],
  };

  const html = renderToStaticMarkup(h(MatchLive, { match, live, now: Date.parse("2026-12-07T18:00:10Z") }));

  // 1. Stats appear first in full-width wide mode, timeline starts collapsed with a toggle button
  assert.match(html, /data-timeline-open="false"/);
  assert.match(html, /data-live-timeline-toggle/);
  assert.match(html, /aria-expanded="false"/);
  assert.match(html, /data-stat-rows="" data-wide="true" data-has-poss="true" data-groups="attack,play"/);
  assert.ok(html.indexOf('data-card-title="Statistiques"') < html.indexOf("data-live-prob-row"), "Stats must come before Win Probability row");

  // 2. Win Probability (3/4) + Live Insights (1/4) render together below stats, no TV broadcast card
  assert.match(html, /data-stub-winprob/);
  assert.match(html, /data-live-insights/);
  assert.match(html, /Indicateurs clés/);
  assert.match(html, /\+33 pts/);
  assert.match(html, /Tournant/);
  assert.match(html, /xG \/ tir/);
  assert.match(html, /Buts − xG/);
  assert.match(html, /4-2-3-1/);
  assert.doesNotMatch(html, /Diffusion TV|data-match-broadcast/, "TV broadcast card must be absent from MatchLive");

  // 3. Goal with playerName: "TBD" renders "But" without "TBD" and without duplicate subtitle
  assert.doesNotMatch(html, /\bTBD\b/i, "TBD placeholder must never render in MatchLive");
  assert.match(html, /<strong>But<\/strong><b class="score">1–0<\/b>/, "unnamed goal renders 'But' + score only");
  assert.match(html, /<strong>Ousmane Dembélé<\/strong>/, "confirmed scorer renders normally");
});
