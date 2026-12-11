/**
 * Strict TDD regression suite for Codex review findings on PR #408 and PR #419 (CF-1..CF-2).
 */
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const FE = path.join(ROOT, "dashboard/frontend/src");

test("CF-1: cardsOf matches companion redcard 1-to-1 so an unrelated straight red in the same minute is preserved", async () => {
  const { cardsOf, cardCount } = await import(path.join(FE, "services/match-tabs.js"));
  const match = { home: { id: "t_h" }, away: { id: "t_a" } };
  const events = [
    { event_type: "secondyellow", team_id: "t_h", minute: 70, minute_added: 0, player: { id: "p_a", name: "A" } },
    { event_type: "redcard", team_id: "t_h", minute: 70, minute_added: 0, player: { id: "p_a", name: "A" } },
    { event_type: "redcard", team_id: "t_h", minute: 70, minute_added: 0, player: null },
  ];
  const cards = cardsOf(events, match);
  assert.equal(cards.length, 2, `Expected 2 dismissals (1 secondyellow + 1 separate unidentified red), got ${cards.length}`);
  assert.equal(cardCount(cards).home.red, 2);
});

test("CF-2: gameStates preserves chronology when an extra-time match has both classified and unclassified goals", async () => {
  const { gameStates } = await import(path.join(FE, "services/club-game-states.js"));
  const rows = [
    {
      gf: 1,
      ga: 1,
      points: 1,
      match: {
        id: "m_et",
        extraTime: true,
        shots: [
          { isGoal: true, teamId: "t_me", minute: 100, period: "extra_time" },
          { isGoal: true, teamId: "t_opp", minute: 110, period: null },
        ],
      },
    },
  ];
  const st = gameStates(rows, "t_me");
  assert.equal(st.scoredFirst.matches, 1, "100' goal must occur before 110' equaliser");
  assert.equal(st.concededFirst.matches, 0);
  assert.equal(st.minutes.lead, 10);
  assert.equal(st.minutes.level, 110);
});
