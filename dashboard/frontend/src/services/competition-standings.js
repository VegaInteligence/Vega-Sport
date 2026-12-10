import { FEATURED_EUROPE_IDS } from "./competition-selector.js";
import { seasonStartYear } from "./standings-zones.js";
// Preferred first divisions in the available PitchAPI catalogue.
export const COUNTRY_LEAGUES = {
  FR: "l_3FJFUl", GB: "l_4WFCIZ", DE: "l_1Isor4", ES: "l_0ErfuF",
  IT: "l_0ALvwF", PT: "l_4QexZg", NL: "l_4H43wr", BE: "l_2L6d1F",
  CH: "l_4d6Bwl", AT: "l_3zsMpo", TR: "l_0S1uaf", HR: "l_2tFk9k",
  CZ: "l_0F4I4F", DK: "l_49Zmno", FI: "l_3Ci5Cg", GR: "l_3xwVF2",
  IE: "l_1eJSA7", IS: "l_1TTHxD", IL: "l_16Sq13",
  NO: "l_0uqFK8", PL: "l_214sqK", RO: "l_0kSJLz", RU: "l_2Mh0jT",
  RS: "l_2xBPKk", SK: "l_4MU9Yh",
};
// Provider country codes are not always ISO alpha-3 (for example ENG and NED).
const PROVIDER_COUNTRIES = { TH: "THA", AU: "AUS", US: "USA", BR: "BRA", AR: "ARG", JP: "JPN", KR: "KOR", MX: "MEX", CA: "CAN", CO: "COL", PE: "PER", QA: "QAT", AE: "UAE", SA: "KSA", ZA: "RSA", CL: "CHI", PY: "PAR", UY: "URU" };
export const DEFAULT_LEAGUE = COUNTRY_LEAGUES.FR;
export const PREFERRED_COMPETITION_KEY = "statarena.preferred-competition.v1";
/** The visitor's country as the hosting saw it on an earlier visit (`/api/visitor-country`). */
export const VISITOR_COUNTRY_KEY = "statarena.visitor-country.v1";

// The result-derived table is suitable only for straightforward league phases.
// Cups and leagues with split/playoff phases require a dedicated standings source.
export const SIMPLE_LEAGUES = new Set([
  "l_3FJFUl", "l_0275VP", "l_4WFCIZ", "l_4DWyTT", "l_0ahLw8",
  "l_1W6idJ", "l_1Isor4", "l_3hvsne", "l_47077Y", "l_0ErfuF",
  "l_3kyHLd", "l_0ALvwF", "l_0jy5yE", "l_4QexZg", "l_4H43wr",
  "l_49KZaB", "l_0S1uaf", "l_1BFfna",
  // Verified pure single-table leagues without intra-league playoffs (GH #432 / VI-223).
  "l_3wr44B", "l_0Lpz1f", "l_0aEfof", "l_1D8Xrl", "l_0uqFK8",
  "l_1XsMdH", "l_1eJSA7", "l_214sqK", "l_2Mh0jT", "l_2tFk9k",
  "l_4auCPk",
]);

export function localeCountry(languages = []) {
  for (const language of languages) {
    try {
      const region = new Intl.Locale(language).region;
      if (region && /^[A-Z]{2}$/.test(region)) return region;
    } catch {}
  }
  return null;
}

export function preferredCompetition(catalog, saved, country) {
  const available = new Set(catalog.map((competition) => competition.id));
  for (const id of [saved, COUNTRY_LEAGUES[country]]) {
    if (id && available.has(id)) return id;
  }
  const providerCountry = PROVIDER_COUNTRIES[country];
  const local = providerCountry ? catalog.filter((competition) => competition.country === providerCountry) : [];
  if (local.length) {
    const firstDivision = local.find((competition) => /(?:league|liga|division|ligue|série|serie)\s*(?:1|one|a)\b/i.test(competition.name || ""));
    return (firstDivision || local[0]).id;
  }
  if (available.has(DEFAULT_LEAGUE)) return DEFAULT_LEAGUE;
  return catalog.find((competition) => SIMPLE_LEAGUES.has(competition.id))?.id || catalog[0]?.id || null;
}

function validTeam(team) {
  return team && typeof team.id === "string" && team.id && typeof team.name === "string" && team.name;
}
function validScore(value) {
  return Number.isInteger(value) && value >= 0;
}

// No deductions, administrative decisions, head-to-head or playoff rules can be
// inferred from scores. Callers must label this as a result-derived table.
export function standingsFromFixtures(fixtures) {
  const matches = new Map();
  for (const fixture of fixtures || []) {
    if (!fixture?.id) continue;
    const previous = matches.get(fixture.id);
    if (!previous || (previous.status !== "finished" && fixture.status === "finished")) matches.set(fixture.id, fixture);
  }
  const teams = new Map(), pairCounts = new Map();
  let played = 0, excluded = 0, lastDate = null, complexSchedule = false;
  function teamRow(team) {
    if (!teams.has(team.id)) teams.set(team.id, { id: team.id, name: team.name, imageUrl: team.image_url || team.imageUrl || "", played: 0, wins: 0, draws: 0, losses: 0, goalsFor: 0, goalsAgainst: 0, points: 0 });
    return teams.get(team.id);
  }
  for (const match of matches.values()) {
    const home = match.home_team, away = match.away_team;
    if (!validTeam(home) || !validTeam(away) || home.id === away.id) {
      if (match.status === "finished") excluded++;
      continue;
    }
    const pair = [home.id, away.id].sort().join("|");
    pairCounts.set(pair, (pairCounts.get(pair) || 0) + 1);
    if (pairCounts.get(pair) > 2) complexSchedule = true;
    const h = teamRow(home), a = teamRow(away);
    if (match.status !== "finished") continue;
    if (!validScore(match.score_home) || !validScore(match.score_away)) { excluded++; continue; }
    const hs = match.score_home, as = match.score_away;
    h.played++; a.played++;
    h.goalsFor += hs; h.goalsAgainst += as;
    a.goalsFor += as; a.goalsAgainst += hs;
    if (hs > as) { h.wins++; a.losses++; h.points += 3; }
    else if (hs < as) { a.wins++; h.losses++; a.points += 3; }
    else { h.draws++; a.draws++; h.points++; a.points++; }
    played++;
    if (/^\d{4}-\d{2}-\d{2}$/.test(match.date || "") && (!lastDate || match.date > lastDate)) lastDate = match.date;
  }
  const rows = [...teams.values()].map((row) => ({ ...row, difference: row.goalsFor - row.goalsAgainst }));
  rows.sort((a, b) => b.points - a.points || b.difference - a.difference || b.goalsFor - a.goalsFor || a.name.localeCompare(b.name, "fr"));
  return { rows, played, excluded, lastDate, complexSchedule };
}

// A complete home-and-away schedule can support a clearly labelled table
// even when the provider offers no standings for this competition.
export function hasCompleteHomeAwaySchedule(fixtures) {
  const matches = new Map();
  for (const match of fixtures || []) {
    if (
      !match?.id ||
      !validTeam(match.home_team) ||
      !validTeam(match.away_team) ||
      match.home_team.id === match.away_team.id
    )
      return false;
    if (!matches.has(match.id)) matches.set(match.id, match);
  }
  const teams = new Set(),
    pairs = new Map();
  for (const match of matches.values()) {
    const home = match.home_team.id,
      away = match.away_team.id;
    teams.add(home);
    teams.add(away);
    const key = [home, away].sort().join("|");
    if (!pairs.has(key)) pairs.set(key, []);
    pairs.get(key).push(home);
  }
  if (teams.size < 3 || pairs.size !== (teams.size * (teams.size - 1)) / 2)
    return false;
  return [...pairs.values()].every(
    (homes) => homes.length === 2 && homes[0] !== homes[1],
  );
}

// Moved from CompetitionStandings.jsx so the preview of a match (§ 81.2, 81.6) applies the same rule.
/** A table the base computed from the results, as the standings read marks it. */
export const resultDerived = (body) => body?.source === "Vega";
/**
 * A result-derived table is only shown for a plain league phase, the rule of
 * ResultStandings below: a league known to be one, or a finished double round-robin
 * (every club has played every other twice), or a European league phase (§ 65). Split and
 * play-off formats need the fixtures, which decide whether a table can be drawn at all.
 */
// A European league phase since 2024/2025 (FAILURE_MODES § 65): one table, eight matches a club at most.
const LEAGUE_PHASE_MATCHES = 8;
export const leaguePhaseTable = (competition, season, tables) =>
  FEATURED_EUROPE_IDS.includes(competition.id) &&
  (seasonStartYear(season) ?? 0) >= 2024 &&
  tables.length === 1 &&
  tables[0].rows.length >= 3 &&
  tables[0].rows.every((row) => (row.played || 0) <= LEAGUE_PHASE_MATCHES);
export const plainLeagueTable = (competition, tables, season) =>
  SIMPLE_LEAGUES.has(competition.id) ||
  leaguePhaseTable(competition, season, tables) ||
  (tables.length === 1 &&
    tables[0].rows.length >= 3 &&
    tables[0].rows.every(
      (row) => row.played === 2 * (tables[0].rows.length - 1),
    ));

const STAGE_KEY = {
  regular: "competitions.phase.regular",
  playoffs: "competitions.phase.playoffs",
  apertura: "competitions.phase.apertura",
  clausura: "competitions.phase.clausura",
};

/**
 * Group `/api/standings` tables by their `stage` in API order (`playoffs` -> `clausura` -> `regular` -> `apertura`).
 * Single-phase editions (no `stage` or only 1 distinct stage) return `hasPhases: false`.
 */
export function standingsPhaseGroups(tables) {
  const list = Array.isArray(tables) ? tables : [];
  const order = [];
  for (const table of list) {
    const stage = table?.stage ?? null;
    if (stage != null && !order.includes(stage)) order.push(stage);
  }
  if (order.length < 2) {
    return { hasPhases: false, phases: [{ stage: order[0] ?? null, tables: list }] };
  }
  return {
    hasPhases: true,
    phases: order.map((stage) => ({
      stage,
      tables: list.filter((table) => table?.stage === stage),
    })),
  };
}

/** Localize a canonical multi-phase standings stage token using the site's `t()` translator. */
export function localizeStandingsStage(stage, t) {
  const key = STAGE_KEY[String(stage || "").toLowerCase()];
  if (!key || typeof t !== "function") return String(stage || "");
  const translated = t(key);
  return translated === key ? String(stage || "") : translated;
}

const OVERALL_STAGE_PRIORITY = { clausura: 0, regular: 1, apertura: 2 };

/**
 * Order standings tables so overall / single-phase league tables come before split playoff pools.
 * Prevents a club ranked #1 in a Relegation Play-offs mini-table from displaying as "#1" overall
 * in match previews, Home Match of the Week, or club profile fallbacks.
 */
export function preferredOverallTables(tables) {
  const list = Array.isArray(tables) ? tables : [];
  if (list.length <= 1) return list;
  const overall = [];
  const playoff = [];
  for (const table of list) {
    if (table?.stage === "playoffs") playoff.push(table);
    else overall.push(table);
  }
  overall.sort((a, b) => {
    const pa = a?.stage != null ? (OVERALL_STAGE_PRIORITY[a.stage] ?? 1) : 1;
    const pb = b?.stage != null ? (OVERALL_STAGE_PRIORITY[b.stage] ?? 1) : 1;
    return pa - pb;
  });
  return [...overall, ...playoff];
}

/** Localize canonical SportScore split group labels ('Title Play-offs', 'Relegation Play-offs', 'Europe Play-offs', 'Group N'). */
export function localizeStandingsGroup(name, t) {
  const raw = String(name || "").trim();
  if (!raw || typeof t !== "function") return raw;
  const low = raw.toLowerCase().replace(/[-–—]/g, " ").replace(/\s+/g, " ");
  let key = null;
  if (/^(?:title|championship|champions'?)\s+(?:play ?offs?|group|round)$/.test(low)) {
    key = "competitions.splitGroup.titlePlayoffs";
  } else if (/^(?:relegation|play ?out)\s*(?:play ?offs?|group|round)?$/.test(low)) {
    key = "competitions.splitGroup.relegationPlayoffs";
  } else if (/^(?:europe|conference(?: league)?|uefa|qualification)\s+(?:play ?offs?|group|round)$/.test(low)) {
    key = "competitions.splitGroup.europePlayoffs";
  }
  if (key) {
    const translated = t(key);
    return translated === key ? raw : translated;
  }
  const grp = /^group\s+([a-z0-9]+)$/i.exec(raw);
  if (grp) {
    const k = "competitions.splitGroup.group";
    const translated = t(k, { name: grp[1] });
    return translated === k ? raw : translated;
  }
  return raw;
}
