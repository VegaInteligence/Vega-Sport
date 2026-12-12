import test from "node:test";
import assert from "node:assert/strict";
import { ctmcOutcome } from "../dashboard/shared/inplay.js";
import { liveForecast, probabilityLines, shareTriplet, withLive } from "../dashboard/frontend/src/services/forecasts.js";
import { tickForecast } from "../dashboard/frontend/src/services/home-insights.js";

const pre = { home: 0.45, draw: 0.3, away: 0.25 };
const rates = { home: 1.6, away: 1.1 };
const model = { version: "inplay-v3", profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15 };
const answer = { status: "not_started", rates, inplay: model, points: [] };
const match = { home: { id: "h" }, away: { id: "a" } };
const live = { status: "in_play", period: "second_half", minute: 90, score: { home: 0, away: 0 }, events: [] };
const goal = { type: "goal", period: "second_half", minute: 92, teamId: "a" };
const scored = { ...live, minuteAdded: 3, score: { home: 0, away: 1 }, events: [goal] };
const triple = p => [p.home, p.draw, p.away];

test("90+0 through 90+7 use the actual elapsed minutes, both clock encodings and late goal time", () => {
  for (let added = 0; added < 8; added++) {
    const state = added >= 2 ? scored : live;
    const expected = ctmcOutcome(1.6, 1.1, 90, 0, state.score.away, 0, 0, model, added);
    for (const clock of [{ minute: 90, minuteAdded: added }, { minute: 90 + added, minuteAdded: null }]) {
      const feed = { ...state, ...clock };
      const chart = probabilityLines(withLive(answer, feed, match));
      assert.deepEqual(triple(chart.end), expected);
      assert.deepEqual(triple(liveForecast(pre, rates, feed, model)), expected);
      if (added >= 2) {
        assert.deepEqual(chart.series[91].score, [0, 0]);
        assert.deepEqual(chart.series[92].score, [0, 1]);
        assert.equal(chart.goals[0].minute, 92);
      }
    }
  }
});

test("no stale chart while the score leads the details or VAR reverses a goal", () => {
  const prior = withLive(answer, live, match);
  assert.equal(probabilityLines(withLive(prior, { ...scored, events: [] }, match)), null);
  const updated = withLive(prior, scored, match);
  assert.equal(probabilityLines(withLive(updated, { ...scored, score: live.score }, match)), null);
  const corrected = withLive(updated, { ...scored, score: live.score, events: [{ ...goal, cancelled: true }] }, match);
  assert.deepEqual(corrected.points.at(-1).score, [0, 0]);
  assert.equal(corrected.events.length, 0);
});

test("stop estimating at 90+8, restore the actual result or resume in extra time", () => {
  for (const feed of [{ ...live, minuteAdded: 8 }, { ...live, minute: 101 }]) {
    assert.equal(liveForecast(pre, rates, feed, model), null);
    assert.equal(probabilityLines(withLive(answer, feed, match)), null);
    assert.deepEqual(triple(withLive(answer, { ...feed, status: "finished" }, match).points.at(-1)), [0, 1, 0]);
  }
  for (const minute of [90, 101, 105]) {
    const extra = { ...live, minute, period: "extra_time" };
    assert.deepEqual(triple(withLive(answer, extra, match).points.at(-1)), triple(liveForecast(pre, rates, extra, model)));
  }
});

test("ticker and chart never display 100 % while the match is running, even for an exact 1", () => {
  for (const home of [0.995, 0.9998, 1]) {
    const forecast = { home, draw: 1 - home, away: 0, isLive: true };
    const labels = shareTriplet(...triple(forecast), true);
    assert.equal(labels.home, "> 99 %");
    assert.deepEqual(triple(tickForecast({ forecast })).map(v => v + " %"), triple(labels));
  }
});

test("ticker and chart agree on effective time, summary cards and dismissals without period tags", () => {
  const now = Date.parse("2026-12-11T21:30Z");
  const dismissal = { minute: 90, minuteAdded: 2, type: "second_yellow", teamId: "h", playerId: "p" };
  const duplicate = { ...dismissal, type: "red_card" };
  const feeds = [
    { ...live, minute: 89, updatedAt: new Date(now - 60_000).toISOString(), reds: { home: 1, away: 0 } },
    { ...live, period: null, minute: 93, events: [dismissal, duplicate] },
    { ...scored, period: null, minute: 93, minuteAdded: null, events: [{ ...goal, period: null }] },
    { ...scored, minute: 90, minuteAdded: null, events: [{ ...goal, period: null }] },
  ];
  for (const feed of feeds) {
    const chart = probabilityLines(withLive(answer, feed, match, { now }));
    const ticker = liveForecast(pre, rates, { ...feed, homeTeam: "h", awayTeam: "a" }, model, { now });
    assert.deepEqual(triple(chart.end), triple(ticker));
  }
});

test("rendered live readout distinguishes 90+3 from extra time and labels the late goal", async () => {
  const { React, compile, renderToStaticMarkup } = await import("./support/render-component.mjs");
  const { default: Chart } = await compile("components/MatchWinProbability.jsx", {
    "./UI.jsx": {},
    "../services/forecasts.js": { shareTriplet },
    "../hooks/useBoxWidth.js": () => [null, 360],
  });
  const chart = probabilityLines(withLive(answer, scored, match));
  const html = renderToStaticMarkup(React.createElement(Chart, { match, chart, bare: true }));
  assert.match(html, /90\+3′ · 0–1/);
  assert.match(html, /90\+2′ 0–1/);
  assert.doesNotMatch(html, /data-extra-time|<dd>100 %/);
});
