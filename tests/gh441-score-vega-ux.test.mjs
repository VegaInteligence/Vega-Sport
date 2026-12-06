/**
 * GH #441 / VI-227 — Score Vega persistence across filters/sorts and strict
 * separation of season Score Vega (/100) vs match Note (/10).
 *
 * Failure modes documented BEFORE implementation (strict TDD):
 *  - FM-1: "score" missing from DEFAULT_COLUMNS, stripped by cleanSettings(), absent from MetricPicker.
 *  - FM-2: playerDirectoryRanking() drops "score" when filtering by league/query; clicking a column sort hides Score Vega.
 *  - FM-3: Competing "Meilleures notes" (grade) ranking preset in PLAYER_RANKINGS.
 *  - FM-4: AdvancedFilters "Note minimale" (gmin) filters 0..100 match grade instead of Score Vega (smin).
 *  - FM-5: PlayerScoutOverview KPI strip & PlayerFloatingBar show competing Note / match beside Score Vega.
 *  - FM-6: PlayerComparison displays raw unscaled 0..100 match grade instead of Score Vega.
 *  - FM-7: PlayerSeasonStats displays season-level Note /10 column competing with Score Vega history.
 *  - FM-8: Club SquadTable & MatchPreview season players card show Note /10 instead of Score Vega (/100).
 *  - FM-9: Terminology "Note Vega" / "Vega Grade" blurs match Note (/10) with Score Vega (/100) across locales.
 */
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = fileURLToPath(new URL("../", import.meta.url));
const FE = path.join(ROOT, "dashboard/frontend/src");

test("FM-1: DEFAULT_COLUMNS starts with score, cleanSettings preserves score and migrates legacy columns without grade", async () => {
  const { DEFAULT_COLUMNS, cleanSettings } = await import(
    path.join(FE, "services/research-storage.js")
  );
  assert.equal(DEFAULT_COLUMNS[0], "score", `Expected 'score' first in DEFAULT_COLUMNS: ${DEFAULT_COLUMNS.join(",")}`);
  assert.ok(!DEFAULT_COLUMNS.includes("grade"), "DEFAULT_COLUMNS must not include season 'grade'");

  // Preserves explicit score column and strips legacy season grade column
  const cleaned = cleanSettings({
    columns: ["score", "matches", "grade", "goals"],
    scoreColumnMigrated: true,
  });
  assert.deepEqual(cleaned.columns, ["score", "matches", "goals"]);
  assert.equal(cleaned.scoreColumnMigrated, true);

  // Returning users with legacy saved columns (no score, no migration flag) get Score Vega prepended once
  const migrated = cleanSettings({
    columns: ["matches", "minutes", "goals", "assists", "xg", "xa", "chancesCreated"],
  });
  assert.equal(migrated.columns[0], "score", "Legacy saved columns must receive 'score' via one-time migration");
  assert.equal(migrated.scoreColumnMigrated, true);

  // Users who deliberately uncheck Score Vega after migration keep their choice
  const unchecked = cleanSettings({
    columns: ["matches", "goals"],
    scoreColumnMigrated: true,
  });
  assert.deepEqual(unchecked.columns, ["matches", "goals"]);

  // MetricPicker offers Score Vega and excludes Note Vega / grade
  const researchUi = fs.readFileSync(path.join(FE, "components/ResearchUI.jsx"), "utf8");
  assert.match(researchUi, /\["score",\s*\{[^}]*players\.colVegaScore/, "MetricPicker must expose 'score' (Score Vega)");
  assert.doesNotMatch(researchUi, /\["grade",\s*\{/, "MetricPicker must not expose season 'grade'");
});

test("FM-2 & FM-3: PLAYER_RANKINGS excludes grade; playerDirectoryRanking keeps score across minutes, league & search filters", async () => {
  const { PLAYER_RANKINGS, playerDirectoryRanking, playerRankingKey } = await import(
    path.join(FE, "services/player-leaderboard.js")
  );
  assert.equal(Object.hasOwn(PLAYER_RANKINGS, "grade"), false, "PLAYER_RANKINGS must remove 'grade' (Meilleures notes)");
  assert.equal(Object.hasOwn(PLAYER_RANKINGS, "score"), true, "PLAYER_RANKINGS must keep 'score'");
  assert.equal(playerRankingKey("grade"), "", "Legacy ?ranking=grade URLs must safely clear to default");

  const base = { query: "", league: "all", leagues: [], match: "all", minutes: 1, ranking: "" };
  assert.equal(playerDirectoryRanking(base, true, true), "score");
  assert.equal(playerDirectoryRanking({ ...base, minutes: 60 }, true, true), "score");
  assert.equal(playerDirectoryRanking({ ...base, league: "l_123456", minutes: 60 }, true, true), "score");
  assert.equal(playerDirectoryRanking({ ...base, leagues: ["l_123456"], minutes: 60 }, true, true), "score");
  assert.equal(playerDirectoryRanking({ ...base, query: "yamal", minutes: 60 }, true, true), "score");
  assert.equal(playerDirectoryRanking({ ...base, ranking: "all" }, true, true), "");
  assert.equal(playerDirectoryRanking({ ...base, ranking: "goals" }, true, true), "goals");

  // PlayersPage defaults sort to Score Vega in compact mode (with safe non-compact fallback)
  const playersPage = fs.readFileSync(path.join(FE, "views/PlayersPage.jsx"), "utf8");
  assert.match(
    playersPage,
    /key:\s*f\.compactMode\s*\?\s*"score"\s*:\s*"grade"/,
    "PlayersPage defaultSort must use Score Vega in compact mode with safe non-compact fallback",
  );
});

test("FM-4: Advanced filters use Score Vega minimal (smin 0..100) and filterPlayerAverages enforces row.score >= minScore", async () => {
  const adv = await import(path.join(FE, "services/advanced-filters.js"));
  const dir = await import(path.join(FE, "services/player-directory.js"));
  const compact = await import(path.join(FE, "services/compact-reads.js"));

  assert.equal(adv.EMPTY_ADVANCED.minScore, null);
  const parsed = adv.parseAdvanced(new URLSearchParams("smin=70&pos=A"));
  assert.equal(parsed.minScore, 70);
  assert.equal(adv.advancedQuery(parsed).smin, "70");
  assert.equal(adv.countAdvanced(parsed), 2);
  const chips = adv.advancedChips(parsed);
  assert.ok(
    chips.some((c) => c.key === "smin" && /Score Vega\s*≥\s*70/.test(c.label)),
    `Expected Score Vega >= 70 chip, got: ${JSON.stringify(chips)}`,
  );

  // Out-of-bounds / junk smin rejected safely
  assert.equal(adv.parseAdvanced(new URLSearchParams("smin=abc")).minScore, null);
  assert.equal(adv.parseAdvanced(new URLSearchParams("smin=-5")).minScore, null);
  assert.equal(adv.parseAdvanced(new URLSearchParams("smin=105")).minScore, null);

  // Client-side filter enforces row.score >= minScore and excludes null scores
  const sample = [
    { minutes: 80, score: 82, profile: { role: { group: "O" } } },
    { minutes: 80, score: 65, profile: { role: { group: "O" } } },
    { minutes: 80, score: null, profile: { role: { group: "O" } } },
  ];
  const kept = dir.filterPlayerAverages(sample, {
    minutes: 60,
    advanced: { ...adv.EMPTY_ADVANCED, minScore: 70 },
  });
  assert.deepEqual(kept.map((r) => r.score), [82]);

  // compact-reads passes smin on directory read when API advertises playerScoreMin, omits on older APIs, and clears on cohort read
  const fakeF = {
    season: "2025/2026",
    focus: "all",
    manifest: { storage: "aws-relational", seasons: [], capabilities: { playerScoreMin: true } },
    filters: {
      query: "",
      league: "all",
      leagues: [],
      match: "all",
      minutes: 60,
      basis: "perMatch",
      ranking: "score",
      advanced: { ...adv.EMPTY_ADVANCED, minScore: 72 },
    },
  };
  assert.equal(compact.playerReadParams(fakeF, { sort: { key: "score", direction: "desc" } }).smin, "72");
  assert.equal(compact.playerReadParams(fakeF, { cohort: true }).smin, "");
  const olderF = { ...fakeF, manifest: { storage: "aws-relational", seasons: [], capabilities: {} } };
  assert.equal("smin" in compact.playerReadParams(olderF, { sort: { key: "score", direction: "desc" } }), false);

  // AdvancedFilters UI binds Score Vega minimal (smin) instead of minGrade (gmin)
  const advUi = fs.readFileSync(path.join(FE, "components/AdvancedFilters.jsx"), "utf8");
  assert.match(advUi, /filters\.minScore/, "AdvancedFilters.jsx must label Score Vega minimal");
  assert.match(advUi, /minScore/, "AdvancedFilters.jsx must wire advanced.minScore");
  assert.doesNotMatch(advUi, /filters\.minGrade/, "AdvancedFilters.jsx must not keep filters.minGrade");

  // Saved searches preserve smin through cleanResearch(), and preset/profile jumps clear smin alongside gmin
  const storage = await import(path.join(FE, "services/research-storage.js"));
  const cleanedResearch = storage.cleanResearch({
    version: 1,
    lists: [],
    views: [{ id: "v1", name: "Top 80+", query: "minutes=60&smin=80&unknown=drop" }],
  });
  assert.equal(cleanedResearch.views[0].query, "minutes=60&smin=80");
  const leaderboard = await import(path.join(FE, "services/player-leaderboard.js"));
  let capturedPatch = null;
  leaderboard.playerLeaderboardHref(
    { season: "2025/2026", href: (_path, patch) => { capturedPatch = patch; return "/joueurs/"; } },
    "goals",
    [],
  );
  assert.equal(capturedPatch.smin, "", "playerLeaderboardHref must clear smin when jumping to a leaderboard preset");
});

test("FM-5..FM-7: Player Profile KPI strip, FloatingBar, Comparison & SeasonStats use Score Vega without competing season Note /10", () => {
  const overview = fs.readFileSync(path.join(FE, "components/PlayerScoutOverview.jsx"), "utf8");
  const scoutCss = fs.readFileSync(path.join(FE, "components/PlayerScout.module.css"), "utf8");
  const rail = fs.readFileSync(path.join(FE, "components/PlayerScoutRail.jsx"), "utf8");
  const comparison = fs.readFileSync(path.join(FE, "components/PlayerComparison.jsx"), "utf8");
  const seasonStats = fs.readFileSync(path.join(FE, "components/PlayerSeasonStats.jsx"), "utf8");

  assert.doesNotMatch(
    overview,
    /player\.overview\.matchGradeAvg/,
    "PlayerScoutOverview season KPI strip must not show competing Note / match",
  );
  assert.match(
    scoutCss,
    /\.kpis\s*\{[^}]*repeat\(5,\s*minmax\(0,\s*1fr\)\)/s,
    "PlayerScout.module.css .kpis must align to 5 season production KPIs on desktop",
  );
  assert.doesNotMatch(
    rail,
    /player\.overview\.matchGradeAvg/,
    "PlayerFloatingBar must show Score Vega instead of Note / match",
  );
  assert.match(
    rail,
    /vega\?\.value[\s\S]*player\.tile\.vegaIndex|player\.tile\.vegaIndex[\s\S]*vega\?\.value/,
    "PlayerFloatingBar must render Score Vega from vega.value",
  );
  assert.match(
    comparison,
    /usePlayerPower|players\.colVegaScore/,
    "PlayerComparison must display Score Vega instead of unscaled raw grade",
  );
  assert.doesNotMatch(
    comparison,
    /profileValue\(profile,\s*"grade"\)/,
    "PlayerComparison must not print unscaled 0..100 match grade",
  );
  assert.doesNotMatch(
    seasonStats,
    /\["grade",\s*td\("club\.squadTable\.vegaGrade"\)\]/,
    "PlayerSeasonStats must not include competing season-level grade column",
  );
});

test("FM-8: Club playerScores merge across pages, attach in clubSquad, and render Score Vega (/100) in SquadTable & MatchPreview", async () => {
  const { mergeActorPages } = await import(path.join(FE, "services/compact-reads.js"));
  const { mergeSeasonData } = await import(path.join(FE, "services/scouting-history.js"));
  const { clubSquad } = await import(path.join(FE, "services/club-analysis.js"));

  const mergedActor = mergeActorPages(
    {
      pages: [
        { matches: [], fixtures: [], appearances: [], teams: [], competitions: [], playerScores: { p_111111: 84.5 } },
        { matches: [], fixtures: [], appearances: [], teams: [], competitions: [], playerScores: { p_222222: 79.2 } },
      ],
      meta: {},
    },
    { storage: "aws-relational" },
    "2025/2026",
  );
  assert.deepEqual(mergedActor.playerScores, { p_111111: 84.5, p_222222: 79.2 });

  const mergedSeason = mergeSeasonData([
    { matches: [], fixtures: [], appearances: [], teams: [], competitions: [], metrics: [], playerScores: { p_111111: 84.5 } },
    { matches: [], fixtures: [], appearances: [], teams: [], competitions: [], metrics: [], playerScores: { p_333333: 75.1 } },
  ]);
  assert.deepEqual(mergedSeason.playerScores, { p_111111: 84.5, p_333333: 75.1 });

  const squad = clubSquad(
    {
      appearances: [
        {
          id: "m1:p_111111",
          matchId: "m1",
          playerId: "p_111111",
          playerName: "Lamine Yamal",
          teamId: "t_barca",
          minutes: 90,
          starter: true,
          grade: 78,
        },
        {
          id: "m1:p_999999",
          matchId: "m1",
          playerId: "p_999999",
          playerName: "Youth Debut",
          teamId: "t_barca",
          minutes: 15,
          starter: false,
          grade: null,
        },
      ],
      playerScores: { p_111111: 84.5 },
    },
    { id: "t_barca", games: [{ id: "m1", status: "finished" }], forms: [] },
  );
  const yamal = squad.profiles.find((p) => p.id === "p_111111");
  const youth = squad.profiles.find((p) => p.id === "p_999999");
  assert.equal(yamal?.score, 84.5);
  assert.equal(youth?.score, null);

  const clubUi = fs.readFileSync(path.join(FE, "components/ClubScoutUI.jsx"), "utf8");
  assert.match(clubUi, /player\.score/, "ClubScoutUI SquadTable must render player.score (Score Vega)");
  assert.match(clubUi, /players\.colVegaScore/, "ClubScoutUI SquadTable header must use Score Vega");
  assert.doesNotMatch(
    clubUi,
    /matchGrade10\(player\.grade\)/,
    "ClubScoutUI SquadTable must not display matchGrade10(player.grade)",
  );

  const matchPreview = fs.readFileSync(path.join(FE, "components/MatchPreview.jsx"), "utf8");
  assert.match(matchPreview, /b\.score\s*-\s*a\.score|b\.p\.score\s*-\s*a\.p\.score/, "MatchPreview NotesCard must rank by Score Vega");
  assert.match(matchPreview, /<Grade\s+value=\{p\.score\}/, "MatchPreview NotesCard must render Score Vega pill (/100)");
  assert.doesNotMatch(matchPreview, /<Grade\s+value=\{p\.grade\}\s+scale=\{10\}/, "MatchPreview NotesCard must not render season /10 grade");
});

test("FM-9: All 8 locales remove ambiguous 'Note Vega / Vega Grade' labels and define filters.minScore cleanly", async () => {
  const LOCALES = ["fr", "en", "es", "de", "it", "nl", "pt", "ru"];
  const AMBIGUOUS = /^(Note Vega|Vega Grade|Nota Vega|Vega-Note|Voto Vega|Vega-cijfer|Оценка Vega)$/i;
  const FORBIDDEN_VERSIONS = /\b(v8|v9(\.1)?|v10(\.1)?|v2(\.1)?|VOR)\b/i;

  for (const code of LOCALES) {
    const { default: dict } = await import(path.join(FE, `i18n/messages/${code}.js`));
    assert.ok(dict["filters.minScore"], `${code}.js missing filters.minScore`);
    assert.ok(dict["filters.minScorePlaceholder"], `${code}.js missing filters.minScorePlaceholder`);
    assert.doesNotMatch(
      dict["common.vegaGrade"] || "",
      AMBIGUOUS,
      `${code}.js common.vegaGrade must not keep ambiguous 'Note Vega / Vega Grade': ${dict["common.vegaGrade"]}`,
    );
    assert.doesNotMatch(
      dict["filters.minScore"],
      FORBIDDEN_VERSIONS,
      `${code}.js filters.minScore leaks internal version`,
    );
  }

  const cardsServer = fs.readFileSync(path.join(FE, "i18n/cards-server.js"), "utf8");
  assert.doesNotMatch(
    cardsServer,
    /vegaGrade:\s*"(Note Vega|Vega Grade|Nota Vega|Vega-Note|Voto Vega|Vega-cijfer|Оценка Vega)"/,
    "cards-server.js must not reuse ambiguous 'Note Vega / Vega Grade' label for match grades",
  );
});
