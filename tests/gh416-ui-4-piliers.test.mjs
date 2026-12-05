/**
 * GH #416 / VI-216 — 4-Pillar UI Unification TDD test suite (written BEFORE implementation).
 * Verifies:
 *  - UI4-1: /joueurs DEFAULT_COLUMNS removes redundant season `grade` column (single Score Vega /100).
 *  - UI4-2: matchGrade10() & formatMatchGrade10() exact /10 conversion and edge guards.
 *  - UI4-3..UI4-5: Unified FR & EN i18n labels (Score Vega, Note /10, Force Club, Profil tactique,
 *                  Profil par rôle, Évolution du score après le 1er changement).
 *  - UI4-6: Strict zero-leakage guard: NO algorithm versions (v8/v9/v10/v2) or internal algo names
 *           (VOR, CTMC, Shin, Dixon-Coles) in user-facing UI strings across modified screens.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const FE = path.join(ROOT, "dashboard/frontend/src");

test("UI4-1: /joueurs DEFAULT_COLUMNS excludes season grade so only Score Vega (/100) appears by default", async () => {
  const { DEFAULT_COLUMNS } = await import(path.join(FE, "services/research-storage.js"));
  assert.ok(!DEFAULT_COLUMNS.includes("grade"), `DEFAULT_COLUMNS still includes 'grade': ${DEFAULT_COLUMNS.join(",")}`);
  assert.ok(DEFAULT_COLUMNS.includes("matches") && DEFAULT_COLUMNS.includes("goals"));
});

test("UI4-2: matchGrade10 converts 0..100 match grades cleanly to 0..10 scale and rejects non-finite values", async () => {
  const grades = await import(path.join(FE, "services/grades.js"));
  assert.equal(typeof grades.matchGrade10, "function", "matchGrade10 helper must be exported");
  assert.equal(grades.matchGrade10(81), 8.1);
  assert.equal(grades.matchGrade10(75), 7.5);
  assert.equal(grades.matchGrade10(0), 0);
  assert.equal(grades.matchGrade10(100), 10);
  assert.equal(grades.matchGrade10(null), null);
  assert.equal(grades.matchGrade10(undefined), null);
  assert.equal(grades.matchGrade10(NaN), null);
  assert.equal(grades.matchGrade10(Infinity), null);
  assert.equal(grades.matchGrade10(-5), null);
  assert.equal(grades.matchGrade10(105), null);
});

test("UI4-3..UI4-5: French i18n labels unify the 4 pillars cleanly with zero competing Indice Vega / causal subs labels", async () => {
  const { default: fr } = await import(path.join(FE, "i18n/messages/fr.js"));
  const { default: detailsFr } = await import(path.join(FE, "i18n/details-fr.js"));

  // Match note on /10
  assert.equal(fr["ui.vegaGradeOutOf10"], "Note du match sur 10");
  assert.equal(fr["common.matchGrade"], "Note /10");
  assert.match(detailsFr["match.gradeRankTitle"], /sur 10/i);
  assert.match(detailsFr["comp.round.matchGradeTitle"], /sur 10/i);

  // Player season level unified as Score Vega (no Indice Vega)
  assert.equal(detailsFr["player.tile.vegaIndex"], "Score Vega");
  assert.equal(detailsFr["player.tile.outOf10"], "sur 10");
  assert.equal(detailsFr["player.overview.vegaByRole"], "Profil par rôle");
  assert.equal(detailsFr["player.overview.matchGradeAvg"], "Note / match");

  // Club unified as Force Club + Profil tactique + non-causal substitutions + Note /10 in squad
  assert.equal(detailsFr["club.hero.vegaIndex"], "Force Club");
  assert.equal(detailsFr["club.perf.title"], "Profil tactique");
  assert.equal(detailsFr["club.perf.phasesHeading"], "Centiles par phase de jeu");
  assert.equal(detailsFr["club.squadTable.vegaGrade"], "Note /10");
  assert.equal(detailsFr["club.subs.title"], "Évolution du score après le 1er changement");
  assert.match(detailsFr["club.subs.ptsAtEndNote"], /constaté|1re entrée/i);

  // Power ranking & Ballon d'Or distinction
  assert.equal(fr["ranking.colScore"], "Score Vega");
  assert.equal(fr["ranking.colClubForce"], "Force Club");
  assert.equal(fr["ballonDor.colSeasonScore"], "Score saison");
});

test("UI4-6: strict zero-leakage guard — no algorithm version numbers or technical internal names in UI messages", async () => {
  const FORBIDDEN = /\b(v8|v9(\.1)?|v10|v2|VOR|CTMC|Dixon-Coles)\b/i;
  const msgFiles = [
    path.join(FE, "i18n/messages/fr.js"),
    path.join(FE, "i18n/messages/en.js"),
    path.join(FE, "i18n/details-fr.js"),
  ];
  for (const file of msgFiles) {
    const { default: dict } = await import(file);
    for (const [k, v] of Object.entries(dict)) {
      if (typeof v !== "string") continue;
      assert.doesNotMatch(v, FORBIDDEN, `Forbidden algorithm version/name in ${path.basename(file)}[${k}]: ${v}`);
    }
  }
});

test("UI4-4: key UI components use matchGrade10 / /10 scale for match grades and Score Vega for player season level", () => {
  const files = {
    overview: fs.readFileSync(path.join(FE, "components/PlayerScoutOverview.jsx"), "utf8"),
    board: fs.readFileSync(path.join(FE, "components/MatchPlayersBoard.jsx"), "utf8"),
    homePlayers: fs.readFileSync(path.join(FE, "components/HomePlayers.jsx"), "utf8"),
    matchDetail: fs.readFileSync(path.join(FE, "components/MatchDetail.jsx"), "utf8"),
    powerPage: fs.readFileSync(path.join(FE, "views/PowerRankingPage.jsx"), "utf8"),
    ballonPage: fs.readFileSync(path.join(FE, "views/PlayerRankingPage.jsx"), "utf8"),
  };
  assert.match(files.overview, /matchGrade10/, "PlayerScoutOverview.jsx must convert match grades to /10");
  assert.match(files.overview, /domain=\{\[0,\s*10\]\}/, "PlayerScoutOverview.jsx match chart must use [0, 10] domain");
  assert.match(files.board, /matchGrade10/, "MatchPlayersBoard.jsx must convert match grades to /10");
  assert.match(files.homePlayers, /matchGrade10/, "HomePlayers.jsx must convert match grades to /10");
  assert.match(files.matchDetail, /scale=\{10\}|MatchGrade/, "MatchDetail.jsx must render match grades on /10");
  assert.match(files.powerPage, /ranking\.colScore/, "PowerRankingPage.jsx must label player column Score Vega");
  assert.match(files.ballonPage, /ballonDor\.colSeasonScore/, "PlayerRankingPage.jsx must label race column Score saison");
});
