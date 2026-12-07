import test from "node:test";
import assert from "node:assert/strict";
import {
  clearFantasyCache,
  fetchFantasyLeagueStandings,
  parseRosterText,
  resolveManualRoster,
  searchCartolaTeams,
  syncFantasyTeam,
} from "../dashboard/frontend/src/server/fantasy-sync.js";

function mockJsonResponse(body, status = 200) {
  return new Response(body === null ? "" : JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

test("Pulselive live sync (FPL & Liga Portugal) matches players and resolves Vega club IDs", async () => {
  clearFantasyCache();
  const fetcher = async (url) => {
    const u = String(url);
    if (u.includes("fantasy.premierleague.com/api/bootstrap-static/")) {
      return mockJsonResponse({
        events: [{ id: 14, is_current: true }],
        teams: [
          { id: 1, name: "Arsenal" },
          { id: 2, name: "Brighton" },
        ],
        elements: [
          { id: 10, web_name: "Saka", first_name: "Bukayo", second_name: "Saka", team: 1, element_type: 3 },
          { id: 20, web_name: "Groß", first_name: "Pascal", second_name: "Groß", team: 2, element_type: 3 },
        ],
      });
    }
    if (u.includes("fantasy.premierleague.com/api/entry/21918/event/14/picks/")) {
      return mockJsonResponse({
        picks: [
          { element: 10, position: 1, is_captain: true, is_vice_captain: false },
          { element: 20, position: 12, is_captain: false, is_vice_captain: true },
        ],
      });
    }
    if (u.includes("fantasy.premierleague.com/api/entry/21918/")) {
      return mockJsonResponse({
        id: 21918,
        name: "North London XI",
        player_first_name: "Hugo",
        player_last_name: "L",
        current_event: 14,
        summary_overall_points: 912,
        summary_overall_rank: 42000,
      });
    }
    if (u.includes("/api/search?")) {
      const q = new URL(u).searchParams.get("q") || "";
      if (q.includes("saka")) {
        return mockJsonResponse({
          players: [{ id: "p_402hSM", name: "B. Saka", meta: "Arsenal FC", imageUrl: "https://cdn.test/saka.webp", outside: false, rank: 1 }],
          clubs: [],
        });
      }
      if (q.includes("groß")) {
        return mockJsonResponse({
          players: [{ id: "p_2QcUKx", name: "P. Groß", meta: "Brighton & Hove Albion FC", imageUrl: "https://cdn.test/gross.webp", outside: false, rank: 1 }],
          clubs: [],
        });
      }
      if (q.includes("arsenal")) {
        return mockJsonResponse({
          players: [],
          clubs: [{ id: "t_1gkhxH", name: "Arsenal FC" }],
        });
      }
      if (q.includes("brighton")) {
        return mockJsonResponse({
          players: [],
          clubs: [{ id: "t_3eV7Ev", name: "Brighton & Hove Albion FC" }],
        });
      }
      return mockJsonResponse({ players: [], clubs: [] });
    }
    return mockJsonResponse({}, 404);
  };

  const out = await syncFantasyTeam(
    { providerId: "fpl", teamId: "https://fantasy.premierleague.com/entry/21918/event/14", season: "2026/2027" },
    { fetchImpl: fetcher, apiOrigin: "https://api.vega.test" },
  );
  assert.equal(out.ok, true);
  assert.equal(out.teamName, "North London XI");
  assert.equal(out.gameweek, 14);
  assert.equal(out.totalPoints, 912);
  assert.equal(out.matchedCount, 2);
  assert.equal(out.players[0].vegaPlayerId, "p_402hSM");
  assert.equal(out.players[0].vegaTeamId, "t_1gkhxH");
  assert.equal(out.players[0].isCaptain, true);
  assert.equal(out.players[1].vegaPlayerId, "p_2QcUKx");
  assert.equal(out.players[1].vegaTeamId, "t_3eV7Ev");
  assert.equal(out.players[1].isBench, true);
});

test("Cartola FC live sync filters coach, falls back to previous round, and supports team search", async () => {
  clearFantasyCache();
  const fetcher = async (url) => {
    const u = String(url);
    if (u.endsWith("/mercado/status")) return mockJsonResponse({ rodada_atual: 38, status_mercado: 1 });
    if (u.endsWith("/clubes")) return mockJsonResponse({ 262: { id: 262, nome: "Flamengo" } });
    if (u.includes("/time/slug/meu-time-fc/38")) return new Response(null, { status: 204 });
    if (u.includes("/time/slug/meu-time-fc/37")) {
      return mockJsonResponse({
        time: { time_id: 99, slug: "meu-time-fc", nome: "Meu Time FC", nome_cartola: "Carlos" },
        capitao_id: 501,
        pontos_campeonato: 2145.6,
        rodada_atual: 37,
        atletas: [
          { atleta_id: 501, apelido: "Pedro", nome: "Pedro Guilherme", posicao_id: 5, clube_id: 262 },
          { atleta_id: 999, apelido: "Filipe Luís", nome: "Filipe Luís", posicao_id: 6, clube_id: 262 }, // coach
        ],
      });
    }
    if (u.includes("/times?q=flamengo")) {
      return mockJsonResponse([{ time_id: 99, slug: "meu-time-fc", nome: "Meu Time FC", nome_cartola: "Carlos" }]);
    }
    if (u.includes("/api/search?")) {
      const q = new URL(u).searchParams.get("q") || "";
      if (q.includes("pedro")) {
        return mockJsonResponse({
          players: [{ id: "p_pedro1", name: "Pedro", meta: "CR Flamengo", imageUrl: "", outside: false, rank: 0 }],
          clubs: [],
        });
      }
      if (q.includes("flamengo")) {
        return mockJsonResponse({ players: [], clubs: [{ id: "t_fla01", name: "CR Flamengo" }] });
      }
      return mockJsonResponse({ players: [], clubs: [] });
    }
    return mockJsonResponse({}, 404);
  };

  const synced = await syncFantasyTeam(
    { providerId: "cartola", teamId: "https://cartola.globo.com/#/time/meu-time-fc", season: "2026/2027" },
    { fetchImpl: fetcher, apiOrigin: "https://api.vega.test" },
  );
  assert.equal(synced.ok, true);
  assert.equal(synced.teamName, "Meu Time FC");
  assert.equal(synced.gameweek, 37);
  assert.equal(synced.totalPoints, 2146);
  assert.equal(synced.players.length, 1); // coach excluded
  assert.equal(synced.players[0].isCaptain, true);
  assert.equal(synced.players[0].vegaPlayerId, "p_pedro1");
  assert.equal(synced.players[0].vegaTeamId, "t_fla01");

  const search = await searchCartolaTeams("flamengo", { fetchImpl: fetcher });
  assert.equal(search.ok, true);
  assert.equal(search.teams[0].slug, "meu-time-fc");
});

test("Fantrax live sync prompts for team selection when league has multiple teams, then resolves roster", async () => {
  clearFantasyCache();
  const fetcher = async (url) => {
    const u = String(url);
    if (u.includes("getLeagueInfo")) return mockJsonResponse({ leagueName: "US MLS Dynasty" });
    if (u.includes("getTeamRosters")) {
      return mockJsonResponse({
        period: 12,
        rosters: {
          tm1: { teamName: "Miami Stars", rosterItems: [{ id: "fx1", position: "F", status: "ACTIVE" }] },
          tm2: { teamName: "LA Galaxy XI", rosterItems: [{ id: "fx2", position: "M", status: "ACTIVE" }] },
        },
      });
    }
    if (u.includes("getPlayerIds?sport=MLS")) {
      return mockJsonResponse({ fx1: { name: "Messi, Lionel", team: "Inter Miami", position: "F" } });
    }
    if (u.includes("/api/search?")) {
      const q = new URL(u).searchParams.get("q") || "";
      if (q.includes("messi")) {
        return mockJsonResponse({
          players: [{ id: "p_1mZO3B", name: "Lionel Messi", meta: "Inter Miami CF", outside: false, rank: 0 }],
          clubs: [],
        });
      }
      if (q.includes("miami")) {
        return mockJsonResponse({ players: [], clubs: [{ id: "t_1rgPN4", name: "Inter Miami CF" }] });
      }
      return mockJsonResponse({ players: [], clubs: [] });
    }
    return mockJsonResponse({}, 404);
  };

  const step1 = await syncFantasyTeam(
    { providerId: "fantrax", teamId: "leagueABC123", season: "2026/2027" },
    { fetchImpl: fetcher, apiOrigin: "https://api.vega.test" },
  );
  assert.equal(step1.ok, true);
  assert.equal(step1.needsTeamSelection, true);
  assert.equal(step1.teams.length, 2);

  const step2 = await syncFantasyTeam(
    { providerId: "fantrax", teamId: "leagueABC123", subTeamId: "tm1", season: "2026/2027" },
    { fetchImpl: fetcher, apiOrigin: "https://api.vega.test" },
  );
  assert.equal(step2.ok, true);
  assert.equal(step2.teamId, "leagueABC123:tm1");
  assert.equal(step2.teamName, "Miami Stars");
  assert.equal(step2.players[0].vegaPlayerId, "p_1mZO3B");
  assert.equal(step2.players[0].vegaTeamId, "t_1rgPN4");
});

test("parseRosterText & resolveManualRoster import squads for USA MLS, France MPG, Spain LaLiga, etc.", async () => {
  clearFantasyCache();
  const parsed = parseRosterText("1. Kylian Mbappé (C) €25M\n2. Lamine Yamal [ATT], Lionel Messi");
  assert.equal(parsed.length, 3);
  assert.equal(parsed[0].name, "Kylian Mbappé");
  assert.equal(parsed[0].isCaptain, true);
  assert.equal(parsed[1].name, "Lamine Yamal");
  assert.equal(parsed[2].name, "Lionel Messi");

  const fetcher = async (url) => {
    const q = new URL(String(url)).searchParams.get("q") || "";
    if (q.includes("mbappe")) {
      return mockJsonResponse({
        players: [{ id: "p_217YMB", name: "Kylian Mbappé", meta: "Real Madrid CF", outside: false, rank: 0 }],
        clubs: [],
      });
    }
    if (q.includes("real madrid")) {
      return mockJsonResponse({ players: [], clubs: [{ id: "t_4NZcri", name: "Real Madrid CF" }] });
    }
    return mockJsonResponse({ players: [], clubs: [] });
  };

  const resolved = await resolveManualRoster(
    { providerId: "mpg", text: "1. Kylian Mbappé (C)\n2. Unknown Ghost", season: "2026/2027" },
    { fetchImpl: fetcher, apiOrigin: "https://api.vega.test" },
  );
  assert.equal(resolved.ok, true);
  assert.equal(resolved.matchedCount, 1);
  assert.equal(resolved.totalCount, 2);
  assert.equal(resolved.players[0].vegaPlayerId, "p_217YMB");
  assert.equal(resolved.players[0].vegaTeamId, "t_4NZcri");
  assert.equal(resolved.players[0].isCaptain, true);
  assert.equal(resolved.players[1].matched, false);

  // Validation guards
  assert.equal((await syncFantasyTeam({ providerId: "mpg", teamId: "team-fr" })).code, "MANUAL_IMPORT_PROVIDER");
  assert.equal((await syncFantasyTeam({ providerId: "nope", teamId: "1" })).code, "INVALID_PROVIDER");
  assert.equal((await resolveManualRoster({ providerId: "mls_fantasy", text: "   " })).code, "EMPTY_ROSTER");
});

test("fetchFantasyLeagueStandings retrieves live Pulselive mini-league standings and validates inputs", async () => {
  clearFantasyCache();
  const fetcher = async (url) => {
    const u = String(url);
    if (u.includes("fantasy.premierleague.com/api/leagues-classic/4010/standings/")) {
      return mockJsonResponse({
        league: { id: 4010, name: "Bro Talk" },
        standings: {
          has_next: false,
          results: [
            { rank: 1, last_rank: 2, entry: 99, entry_name: "MarkoReus", player_name: "Mark", total: 933, event_total: 60 },
            { rank: 2, last_rank: 1, entry: 21918, entry_name: "North London XI", player_name: "Hugo", total: 898, event_total: 39 },
          ],
        },
      });
    }
    return mockJsonResponse({}, 404);
  };

  const st = await fetchFantasyLeagueStandings(
    { providerId: "fpl", leagueId: "4010", kind: "classic" },
    { fetchImpl: fetcher },
  );
  assert.equal(st.ok, true);
  assert.equal(st.leagueName, "Bro Talk");
  assert.equal(st.rows.length, 2);
  assert.equal(st.rows[0].teamName, "MarkoReus");
  assert.equal(st.rows[1].teamId, "21918");
  assert.equal(st.rows[1].totalPoints, 898);

  assert.equal((await fetchFantasyLeagueStandings({ providerId: "mpg", leagueId: "1" })).code, "UNSUPPORTED_PROVIDER");
  assert.equal((await fetchFantasyLeagueStandings({ providerId: "fpl", leagueId: "abc" })).code, "INVALID_ID");
});
