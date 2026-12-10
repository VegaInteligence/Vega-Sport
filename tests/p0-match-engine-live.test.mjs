// TDD test for GH #402 / VI-210 (forecasts.js withLive Opta second_yellow dedup & stoppage normalization).
import { test } from "node:test";
import assert from "node:assert/strict";
import { withLive } from "../dashboard/frontend/src/services/forecasts.js";

test("ME-2a/2b: forecasts.js withLive handles Opta second_yellow (deduped) and 90+4 stoppage without false extra time", () => {
  const inplayModel = { profile: [0.13, 0.14, 0.18, 0.16, 0.16, 0.16, 0.07], down: 0.6, up: 1.7, ahead: 0.85, behind: 1.15 };
  const base = { match: "m_aaaaa1", status: "not_started", rates: { home: 1.5, away: 1.2 }, inplay: inplayModel, rho: -0.03, points: [], events: [] };
  const match = { home: { id: "t_1" }, away: { id: "t_2" } };
  const live = {
    status: "finished",
    period: "second_half",
    minute: 95,
    score: { home: 1, away: 0 },
    families: { events: "live" },
    events: [
      { type: "second_yellow", period: "second_half", minute: 60, minuteAdded: 0, teamId: "t_2", playerId: "p_9" },
      { type: "red_card", period: "second_half", minute: 60, minuteAdded: 0, teamId: "t_2", playerId: "p_9" },
      { type: "second_yellow", period: "second_half", minute: 70, minuteAdded: 0, teamId: "t_1", playerId: "p_3" },
      { type: "goal", period: "second_half", minute: 94, minuteAdded: 0, teamId: "t_1", playerId: "p_1" },
    ],
  };
  const out = withLive(base, live, match);
  assert.equal(out.extraTime, undefined);
  assert.equal(out.points.length, 91);
  assert.equal(out.events.filter((e) => e.kind === "red").length, 2);
  const goal = out.events.find((e) => e.kind === "goal");
  assert.deepEqual([goal.minute, goal.added], [90, 4]);
});
