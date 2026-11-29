// GH #305 / VI-182 (GH305-c): frontend Vega-native ID guards accept both 6-char PitchAPI keys
// and 7-digit Vega-native keys ([lptm]_v\d{7}), while still rejecting malformed IDs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { normalizeHomeState } from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";
import { loadPlayerHonours } from "../dashboard/frontend/src/services/player-honours.js";
import { readPlayerDiscipline } from "../dashboard/frontend/src/services/compact-reads.js";
import { loadDisciplineByMatch } from "../dashboard/frontend/src/services/player-discipline.js";
import { loadPlayerSeason } from "../dashboard/frontend/src/services/scouting-history.js";
import { loadPlayerCompetitionFixtures } from "../dashboard/frontend/src/services/player-competition-fixtures.js";
import { readFileSync } from "node:fs";

test("GH305-c: normalizeHomeState accepts l_v/t_v/p_v native IDs and still drops malformed IDs", () => {
  const valid = normalizeHomeState({
    preferences: { focus: "europe", favoriteLeagueIds: ["l_3FJFUl", "l_v0000292"] },
    personalTeams: ["t_aaaaa1", "t_v0000123"],
    personalPlayers: ["p_2e0FPo", "p_v0165796"],
  });
  assert.equal(valid.clientOnly, undefined);
  assert.deepEqual(valid.preferences.favoriteLeagueIds, ["l_3FJFUl", "l_v0000292"]);
  assert.deepEqual(valid.personalTeams, ["t_aaaaa1", "t_v0000123"]);
  assert.deepEqual(valid.personalPlayers, ["p_2e0FPo", "p_v0165796"]);

  assert.equal(normalizeHomeState({ preferences: { favoriteLeagueIds: ["l_v123"] } }).clientOnly, true);
  assert.equal(normalizeHomeState({ personalTeams: ["t_v12345678"] }).clientOnly, true);
  assert.equal(normalizeHomeState({ personalPlayers: ["p_bad"] }).clientOnly, true);
});

test("GH305-c: loadPlayerHonours, readPlayerDiscipline, loadDisciplineByMatch, loadPlayerSeason, and competition fixtures accept v\\d{7} IDs", async () => {
  let asked = [];
  const okJson = (body) =>
    new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });

  // loadPlayerHonours accepts p_v0009401
  const honours = await loadPlayerHonours("p_v0009401", "Test", async (url) => {
    asked.push(String(url));
    return okJson({ available: true, honours: [], sourceUrl: "https://en.wikipedia.org/wiki/Test" });
  });
  assert.equal(asked.length, 1);
  assert.match(asked[0], /id=p_v0009401/);
  assert.equal(honours.sourceUrl, "https://en.wikipedia.org/wiki/Test");

  // readPlayerDiscipline accepts m_v0009401
  asked = [];
  const disc = await readPlayerDiscipline(
    { publicationVersion: "7" },
    "2026/2027",
    "p_v0009401",
    ["m_v0009401", "m_bad"],
    {
      fetcher: async (url) => {
        asked.push(String(url));
        return okJson({
          data: { yellow: 1, directRed: 0, secondYellow: 0, covered: 1, total: 1 },
          meta: { generation: "7" },
        });
      },
    },
  );
  assert.equal(asked.length, 1);
  assert.match(asked[0], /matches=m_v0009401\b/);
  assert.equal(disc.yellow, 1);

  // loadDisciplineByMatch keeps m_v0009401 matches instead of dropping them
  const ensured = [];
  const byMatch = await loadDisciplineByMatch(
    {
      payloads: new Map([["m_v0009401:events", { data: { events: [{ event_type: "yellowcard", player: { id: "p_v0009401" } }] } }]]),
      ensureEndpoint: async (match) => {
        ensured.push(match.id);
      },
    },
    [{ id: "m_v0009401" }, { id: "m_bad" }],
    "p_v0009401",
  );
  assert.deepEqual(ensured, ["m_v0009401"]);
  assert.equal(byMatch.get("m_v0009401")?.yellow, 1);

  // loadPlayerCompetitionFixtures accepts l_v0000292 (instead of short-circuiting to [])
  await assert.rejects(
    loadPlayerCompetitionFixtures(
      { storage: "aws-relational", capabilities: { compactReads: { club: false } } },
      [],
      "p_v0009401",
      "l_v0000292",
    ),
    /Rencontres d’équipe indisponibles/,
  );

  // loadPlayerSeason uses compact player read for competition=l_v0000292
  asked = [];
  const seasonRead = await loadPlayerSeason(
    {
      storage: "aws-relational",
      publicationVersion: "7",
      capabilities: { compactReads: { player: true } },
      seasons: [{ id: "2026/2027", chunks: [{ leagueId: "l_v0000292" }] }],
    },
    "p_v0009401",
    "2026/2027",
    "l_v0000292",
    null,
    {
      fetcher: async (url) => {
        asked.push(String(url));
        return okJson({
          data: { matches: [], fixtures: [], appearances: [], teams: [], competitions: [], metrics: [] },
          meta: { generation: "7" },
          pagination: { page: 1, limit: 25, total: 0, pages: 1, generation: "7" },
        });
      },
    },
  );
  assert.ok(asked.some((u) => u.includes("player=p_v0009401") && u.includes("leagues=l_v0000292")), JSON.stringify(asked));
  assert.equal(seasonRead.season, "2026/2027");
});

test("GH305-c: no remaining PitchAPI-only {6} regexes in player/club/match page guards", () => {
  const files = [
    "dashboard/frontend/src/views/PlayersPage.jsx",
    "dashboard/frontend/src/views/ClubsPage.jsx",
    "dashboard/frontend/src/views/PlayerMatchesPage.jsx",
    "dashboard/frontend/src/hooks/FootballContext.jsx",
    "dashboard/frontend/src/components/PlayerPresenceCard.jsx",
    "dashboard/frontend/src/components/PlayerScoutRail.jsx",
    "dashboard/frontend/src/components/PlayerSeasonStats.jsx",
    "dashboard/frontend/src/components/PlayerSeasonProfile.jsx",
    "dashboard/frontend/src/components/PlayerHonours.jsx",
    "dashboard/frontend/src/services/player-prefetch.js",
    "dashboard/frontend/src/services/navigation-prefetch.js",
    "dashboard/frontend/src/services/scouting-history.js",
  ];
  for (const rel of files) {
    const src = readFileSync(new URL(`../${rel}`, import.meta.url), "utf8");
    assert.doesNotMatch(src, /_\[A-Za-z0-9\]\{6\}\$/, `${rel} still rejects v\\d{7} IDs`);
  }
});
