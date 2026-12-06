// Failing-first regression tests for the 2 Codex P2 review findings on PR #424:
// 1. MatchDetail provisional fallback must clear a retained finished/abandoned snapshot when
//    a strictly newer non-terminal document (e.g. play resumed / clear_provisional) arrives.
// 2. match-nav.js inferRounds() must NOT skip intermediate rounds 2..4 to feed an out-of-order
//    advance round-5 fixture (Aug 5) with an unnamed round-2 fixture (Aug 8).
import test from "node:test";
import assert from "node:assert/strict";
import { resolveProvisionalFallbackDoc } from "../dashboard/frontend/src/services/match-live.js";
import { navMatch, navRounds } from "../dashboard/frontend/src/services/match-nav.js";

test("PR #424 Codex P2-1: resolveProvisionalFallbackDoc clears retained terminal finish when a strictly newer non-terminal doc resumes play", () => {
  const finished = { match: "m_1", status: "finished", generation: 1, revision: 5, score: { home: 2, away: 1 } };
  const resumedNewer = { match: "m_1", status: "in_play", generation: 1, revision: 6, minute: 92 };
  const resumedHigherGen = { match: "m_1", status: "half_time", generation: 2, revision: 1, minute: 45 };
  const staleNonTerminal = { match: "m_1", status: "in_play", generation: 1, revision: 4, minute: 88 };
  const equalNonTerminal = { match: "m_1", status: "in_play", generation: 1, revision: 5, minute: 90 };
  const correctedFinish = { match: "m_1", status: "finished", generation: 1, revision: 6, score: { home: 2, away: 2 } };
  const staleFinish = { match: "m_1", status: "finished", generation: 1, revision: 4, score: { home: 1, away: 1 } };

  // Strictly newer non-terminal document clears withdrawn provisional finish
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, resumedNewer), { data: null, cleared: true });
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, resumedHigherGen), { data: null, cleared: true });
  // Stale or equal-rev non-terminal document must NOT clobber retained terminal finish
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, staleNonTerminal), { data: finished, cleared: false });
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, equalNonTerminal), { data: finished, cleared: false });
  // Missing (404/null) document keeps retained terminal finish
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, null), { data: finished, cleared: false });
  // Newer or equal terminal document updates; older terminal document does not downgrade
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, correctedFinish), { data: correctedFinish, cleared: false });
  assert.deepEqual(resolveProvisionalFallbackDoc(finished, staleFinish), { data: finished, cleared: false });
  // No retained doc: terminal accepted, non-terminal yields null
  assert.deepEqual(resolveProvisionalFallbackDoc(null, correctedFinish), { data: correctedFinish, cleared: false });
  assert.deepEqual(resolveProvisionalFallbackDoc(null, resumedNewer), { data: null, cleared: false });
});

test("PR #424 Codex P2-2: inferRounds refuses to skip rounds 2..4 to assign an unnamed Aug 8 fixture into an advance round-5 fixture on Aug 5", () => {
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
    rounds: Object.fromEntries(
      list.filter((r) => r.round_name).map((r) => [r.id, { name: r.round_name, playoff: false }]),
    ),
  });

  // Complete round 1 on Aug 1, advance round-5 fixture on Aug 5, unnamed round-2 fixture on Aug 8
  const groups = navRounds(
    toNav([
      mkRow("m1a", "c1", "c2", "1", "2026-08-01T15:00:00Z"),
      mkRow("m1b", "c3", "c4", "1", "2026-08-01T17:00:00Z"),
      mkRow("m5_adv", "c1", "c3", "5", "2026-08-05T18:00:00Z"),
      mkRow("m2_unnamed", "c2", "c4", null, "2026-08-08T15:00:00Z"),
    ]),
  );
  const r5 = groups.find((g) => g.name === "5");
  assert.equal(r5?.matches.length, 1, "advance round 5 on Aug 5 must NOT steal unnamed round-2 fixture from Aug 8");

  // Compressed schedule (PR #437 Codex P2): round 1 on Aug 1, absent round 2, round 3 on Aug 6 (5 days = 2.5d/round >= 2d/round)
  const compressed = navRounds(
    toNav([
      mkRow("c1a", "c1", "c2", "1", "2026-08-01T15:00:00Z"),
      mkRow("c1b", "c3", "c4", "1", "2026-08-01T17:00:00Z"),
      mkRow("c3a", "c1", "c3", "3", "2026-08-06T15:00:00Z"),
      mkRow("c3b", "c2", "c4", null, "2026-08-06T17:00:00Z"),
    ]),
  );
  const r3 = compressed.find((g) => g.name === "3");
  assert.equal(r3?.matches.length, 2, "compressed schedule round 3 on Aug 6 must still receive its Aug 6 counterpart");

  // Postponed counterpart (PR #437 Codex P2-2): round 1 on Aug 1, absent round 2, round 3 on Aug 8 + postponed leg on Aug 20
  const postponed = navRounds(
    toNav([
      mkRow("p1a", "c1", "c2", "1", "2026-08-01T15:00:00Z"),
      mkRow("p1b", "c3", "c4", "1", "2026-08-01T17:00:00Z"),
      mkRow("p3a", "c1", "c3", "3", "2026-08-08T15:00:00Z"),
      mkRow("p3b_post", "c2", "c4", null, "2026-08-20T18:00:00Z"),
    ]),
  );
  const r3Post = postponed.find((g) => g.name === "3");
  assert.equal(r3Post?.matches.length, 2, "round 3 on Aug 8 must still complete with its postponed Aug 20 counterpart");
});
