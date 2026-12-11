/**
 * GH #446 / VI-230 — Frontend TDD tests (RED before implementation):
 *  - BD-2: awardCriteria(entry) returns 3 bounded /100 criteria or null when unavailable.
 *  - BD-3: isAwardSeasonSettled() detects finished seasons vs active season so finished
 *          seasons show "Vainqueur · YYYY/YYYY" instead of "En tête de la course".
 */
import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const FE = path.join(ROOT, "dashboard/frontend/src");

test("BD-2: awardCriteria extracts the 3 bounded Ballon d'Or sub-scores and returns null on level fallback", async () => {
  const mod = await import(path.join(FE, "services/ballon-dor.js"));
  assert.equal(typeof mod.awardCriteria, "function", "awardCriteria must be exported");

  assert.deepEqual(
    mod.awardCriteria({
      score: 79.1,
      individualScore: 95.1,
      collectiveScore: 54.5,
      fairPlayScore: 57.4,
      fairPlayCovered: true,
    }),
    {
      individual: 95.1,
      collective: 54.5,
      fairPlay: 57.4,
      fairPlayCovered: true,
    },
  );

  assert.deepEqual(
    mod.awardCriteria({
      score: 70.2,
      individualScore: 94.0,
      collectiveScore: 29.3,
      fairPlayScore: 50.0,
      fairPlayCovered: false,
    }),
    {
      individual: 94.0,
      collective: 29.3,
      fairPlay: 50.0,
      fairPlayCovered: false,
    },
  );

  // Level-ranking fallback or pre-deploy payload without sub-scores -> null (never NaN)
  assert.equal(mod.awardCriteria({ score: 84.5, own: 12.1, club: 9.4 }), null);
  assert.equal(mod.awardCriteria(null), null);
});

test("BD-3: isAwardSeasonSettled distinguishes finished seasons from the active season", async () => {
  const mod = await import(path.join(FE, "services/ballon-dor.js"));
  assert.equal(typeof mod.isAwardSeasonSettled, "function", "isAwardSeasonSettled must be exported");

  const seasons = [{ id: "2026/2027" }, { id: "2025/2026" }, { id: "2024/2025" }, { id: "2021/2022" }];
  const now = Date.parse("2026-12-06T12:00:00Z");

  assert.equal(mod.isAwardSeasonSettled("2026/2027", seasons, "2026/2027", now), false);
  assert.equal(mod.isAwardSeasonSettled("2025/2026", seasons, "2026/2027", now), true);
  assert.equal(mod.isAwardSeasonSettled("2024/2025", seasons, "2026/2027", now), true);
  assert.equal(mod.isAwardSeasonSettled("2021/2022", seasons, "2026/2027", now), true);

  // Even without explicit defaultSeason, falls back to seasons[0].id
  assert.equal(mod.isAwardSeasonSettled("2024/2025", seasons, undefined, now), true);
  assert.equal(mod.isAwardSeasonSettled("2026/2027", seasons, undefined, now), false);

  // Winner label must only activate for a published award ranking, never a /api/rankings/level fallback
  assert.equal(typeof mod.isPublishedAwardRanking, "function", "isPublishedAwardRanking must be exported");
  assert.equal(mod.isPublishedAwardRanking([{ rank: 1, rankingSource: "award", score: 79.1 }]), true);
  assert.equal(mod.isPublishedAwardRanking([{ rank: 1, rankingSource: "level", score: 80.2, own: 12.1 }]), false);
  assert.equal(mod.isPublishedAwardRanking([{ rank: 1, individual: 21.4, collective: 0.5, score: 79.1 }]), true);
  assert.equal(mod.isPublishedAwardRanking([{ rank: 1, own: 12.1, club: 7.2, score: 80.2 }]), false);
  assert.equal(mod.isPublishedAwardRanking(null), false);
  assert.equal(mod.isPublishedAwardRanking([]), false);
});
