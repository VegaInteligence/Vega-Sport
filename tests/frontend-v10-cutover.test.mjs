// Strict TDD tests for #426 / VI-220 (Final frontend cutover to Score Vega v10 & Award v2).
// Covers CUT-4, CUT-5, CUT-6, CUT-7, and CUT-8 (8-locale i18n parity & zero version/algorithm leakage).
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import {
  RANKING_ROLES,
  ROLE_LABEL,
  PROVISIONAL_SHORT,
} from "../dashboard/frontend/src/services/power-ranking.js";
import { localizeVegaParts } from "../dashboard/frontend/src/i18n/details-client.js";
import { SUPPORTED_LANGUAGES } from "../dashboard/frontend/src/i18n/config.js";
import { loadMessages } from "../dashboard/frontend/src/i18n/engine.js";
import DETAILS_FR from "../dashboard/frontend/src/i18n/details-fr.js";
import { buildPlayerReport, loadReport } from "../dashboard/frontend/src/server/report-data.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readSrc = (rel) => readFileSync(path.join(ROOT, rel), "utf8");

test("CUT-4: power-ranking.js exposes all 9 Score Vega positions, keeper_data, and queries /api/rankings/level", () => {
  const roleIds = RANKING_ROLES.map(([id]) => id);
  assert.deepEqual(roleIds, [
    "",
    "goalkeeper",
    "centre_back",
    "full_back",
    "defensive_midfielder",
    "central_midfielder",
    "wide_midfielder",
    "attacking_midfielder",
    "winger",
    "centre_forward",
  ]);
  assert.equal(ROLE_LABEL.attacking_midfielder, "Milieu offensif");
  assert.equal(ROLE_LABEL.wide_midfielder, "Milieu excentré");
  assert.equal(ROLE_LABEL.winger, "Ailier");
  assert.ok(PROVISIONAL_SHORT.keeper_data, "PROVISIONAL_SHORT must include keeper_data");

  const src = readSrc("dashboard/frontend/src/services/power-ranking.js");
  assert.match(src, /\/api\/rankings\/level\?/, "useWholeRanking must query /api/rankings/level");
  assert.doesNotMatch(src, /scope:\s*"all"/, "useWholeRanking must no longer query v8 scope=all");
});

test("CUT-5: ballon-dor.js switches to /api/rankings/award and /api/rankings/level/player and accepts own/club fields", () => {
  const src = readSrc("dashboard/frontend/src/services/ballon-dor.js");
  assert.match(src, /\/api\/rankings\/award\?/, "useBallonDorRanking must query /api/rankings/award");
  assert.match(src, /\/api\/rankings\/level\?/, "useBallonDorRanking must fall back to /api/rankings/level when award is 404");
  assert.match(src, /\/api\/rankings\/level\/player\?/, "playerPowerResource must query /api/rankings/level/player");
  assert.doesNotMatch(src, /\/api\/rankings\/power/, "ballon-dor.js must not query legacy /api/rankings/power");

  const td = (_key, vars) => `own=${vars.own};club=${vars.club}`;
  assert.equal(localizeVegaParts({ own: 14.2, club: 7.2 }, td, "en-US"), "own=14.2;club=7.2");
  assert.equal(localizeVegaParts({ ownContribution: 3.1, clubLevel: 1.4 }, td, "en-US"), "own=3.1;club=1.4");
});

test("CUT-6: PlayerSeasonProfile removes silent client roleAssessments fallback and adds keeper_data provisional key", () => {
  const src = readSrc("dashboard/frontend/src/components/PlayerSeasonProfile.jsx");
  assert.match(src, /keeper_data:\s*"player\.provisional\.keeper_data"/, "PROVISIONAL_KEYS must include keeper_data");
  assert.doesNotMatch(
    src,
    /const best = roleAssessments\(profile, cohorts\)/,
    "PlayerSeasonProfile must not silently compute client roleAssessments as Score Vega when power.score is absent",
  );
});

test("CUT-7: SSR bootstrap, report-data, onboarding, and history switch to /api/rankings/level endpoints", async () => {
  const bootSrc = readSrc("dashboard/frontend/src/server/entity-bootstrap.js");
  assert.match(bootSrc, /\/api\/rankings\/level\/player\?/);
  assert.doesNotMatch(bootSrc, /\/api\/rankings\/power\/player\?/);
  assert.match(bootSrc, /\/api\/rankings\/power\?.*clubs/s, "club Elo must stay on /api/rankings/power?kind=clubs");

  const onboardSrc = readSrc("dashboard/frontend/src/components/AccountOnboardingDialog.jsx");
  assert.match(onboardSrc, /\/api\/rankings\/level\?/);
  assert.doesNotMatch(onboardSrc, /\/api\/rankings\/power\?[^)\n]*players/);

  const availSrc = readSrc("dashboard/frontend/src/services/player-availability.js");
  assert.match(availSrc, /\/api\/rankings\/level\/history\?/);

  // loadReport requests /api/rankings/level/player and buildPlayerReport handles level/player shape (numeric blocks, positionRank/positionCount)
  const called = [];
  const report = await loadReport("p_aaaab1", {
    season: "2025/2026",
    get: async (p) => {
      called.push(p);
      // A season the site publishes and a player the API knows (report-endpoints.test.mjs: S1, E1).
      if (p === "/api/dashboard/manifest") return { seasons: [{ id: "2025/2026" }] };
      if (p === "/api/players/p_aaaab1") return { data: { id: "p_aaaab1", name: "Player" } };
      if (p === "/api/read/player") return { data: { matches: [], appearances: [] } };
      if (p === "/api/rankings/level/player") {
        return {
          player: {
            id: "p_aaaab1",
            score: 79.7,
            rank: 1,
            positionRank: 2,
            positionCount: 412,
            position: "Avant-centre",
            blocks: 11.0,
            provisional: false,
          },
        };
      }
      return null;
    },
  });
  assert.ok(called.includes("/api/rankings/level/player"), "loadReport must query /api/rankings/level/player");
  assert.ok(!called.includes("/api/rankings/power/player"), "loadReport must not query legacy /api/rankings/power/player");
  assert.equal(report.power.score, 79.7);
  assert.equal(report.power.roleRank, 2);
  assert.equal(report.power.roleCount, 412);
  assert.deepEqual(report.power.blocks, []);

  // Direct buildPlayerReport guard when blocks is numeric
  const built = buildPlayerReport({
    id: "p_aaaab1",
    season: "2025/2026",
    read: { data: { matches: [], appearances: [] } },
    power: { player: { score: 70, rank: 10, positionRank: 3, positionCount: 50, blocks: 8.5, provisional: true } },
    profile: null,
    values: null,
    transfers: null,
  });
  assert.equal(built.power.roleRank, 3);
  assert.equal(built.power.roleCount, 50);
  assert.deepEqual(built.power.blocks, []);
});

test("CUT-8: all 8 locales have 9-position + keeper_data keys with zero version/algorithm leakage", async () => {
  const FORBIDDEN = /(?:\b(?:v2|v8|v9(?:\.1)?|v10)\b|\b(?:VOR|CTMC|Dixon-Coles|Shin)\b)/;
  const requiredMsgKeys = [
    "ranking.role.attacking_midfielder",
    "ranking.role.wide_midfielder",
    "ranking.position.attacking_midfielder",
    "ranking.position.wide_midfielder",
    "ranking.position.winger",
    "ranking.provisional.keeper_data",
  ];

  for (const lang of SUPPORTED_LANGUAGES) {
    const dict = await loadMessages(lang);
    for (const key of requiredMsgKeys) {
      assert.equal(typeof dict[key], "string", `${lang}: missing ${key}`);
      assert.ok(dict[key].trim().length > 0, `${lang}: empty ${key}`);
      assert.doesNotMatch(dict[key], FORBIDDEN, `${lang}.${key} leaks internal version/algorithm: ${dict[key]}`);
    }
    assert.ok(!dict["ranking.position.winger"].includes("/"), `${lang}.ranking.position.winger should be pure winger label, got: ${dict["ranking.position.winger"]}`);
  }

  // Details catalogs (fr + 7 json files)
  assert.equal(typeof DETAILS_FR["player.provisional.keeper_data"], "string");
  assert.doesNotMatch(DETAILS_FR["player.provisional.keeper_data"], FORBIDDEN);
  for (const lang of SUPPORTED_LANGUAGES.filter((l) => l !== "fr")) {
    const details = JSON.parse(readSrc(`dashboard/frontend/public/i18n/details/${lang}.json`));
    const val = details["player.provisional.keeper_data"];
    assert.equal(typeof val, "string", `${lang} details missing player.provisional.keeper_data`);
    assert.ok(val.trim().length > 0, `${lang} details empty player.provisional.keeper_data`);
    assert.doesNotMatch(val, FORBIDDEN, `${lang} details player.provisional.keeper_data leaks version/algorithm: ${val}`);
  }
});
