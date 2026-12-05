/**
 * The cup editions of the complementary sources and the cup snapshots, read from
 * api.cup_editions and api.cup_matches (028, 030), which vega/sources/cups.py fills with
 * main's own source projections. Routes name no source (030_neutral_reads.sql):
 * - GET /api/cups/index: the cups, by Vega competition id, with their competition key,
 *   seasons, body `format` and attribution;
 * - GET /api/cups/edition?competition=l_v…&season=: one edition, in main's body for its
 *   format (legacy /api/open-cups, /api/openligadb and /api/nations-results);
 * - GET /api/cup-snapshot?kind=native|standings|edition&competition=l_…&season=: main's
 *   snapshot; `edition` replaces the legacy source kinds;
 * - GET /api/cup-index?kind=supplemental and /api/cup-table?competition=<folder>&season=&kind=:
 *   main's catalogue of complementary competitions (open-matchday) and its table rows,
 *   rebuilt from typed facts (the source's goal minutes, kick-off time and per-row
 *   sub-source are not kept: empty). The retired cup worker's index (kind=worker) is a 404,
 *   and the site reads the catalogue instead.
 *
 * Differences with the legacy read: a field the source left null is omitted (as when it
 * is absent); a snapshot's `worker.checkedAt`/`updatedAt` are the last successful read and
 * the last change of the edition; native and standings snapshots are read from the
 * PitchAPI tables (main: the retired cup worker's files). The cup worker index and the
 * open-matchday tables (/api/cup-index, /api/cup-table, /api/supplemental) stay on main.
 */
import { createHash } from "node:crypto";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { createDataVersions } from "../data-versions.mjs";
import { fixture, forecastOf } from "./matches.mjs";
import { standingsBody } from "./reference.mjs";
import { editionArtworkFields } from "../edition-artwork.mjs";
import { scorersBy, withScorers } from "../international-goals.mjs";

const LEAGUE = /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  YEAR = /^(?:\d{4}(?:[/-]\d{4})?(?: +[A-Za-z][A-Za-z0-9'/ -]{0,60})?|[A-Za-z][A-Za-z0-9_' -]{0,40}\d{4}(?:[/-]\d{4})?)$/;
const iso = (v) => (v instanceof Date ? v.toISOString() : v ?? null);
const isoTs = (v) => (v == null ? null : v instanceof Date ? v.toISOString() : new Date(v).toISOString());
const pair = (a, b) => (a != null && b != null ? [a, b] : null);
// The English round names of frontend/src/services/openligadb.js (main), by French name.
const GERMAN_ROUND_NAMES = {
  "Premier tour": "Round of 64", "Seizièmes de finale": "Round of 32", "Huitièmes de finale": "Round of 16",
  "Quarts de finale": "Quarter-finals", "Demi-finales": "Semi-finals", Finale: "Final",
};
const SOURCES = {
  "open-cups": (e) => ({ name: "OpenFootball", url: e.source_url, license: "CC0-1.0" }),
  openligadb: (e) => ({ name: "OpenLigaDB", url: "https://www.openligadb.de/", dataUrl: e.data_url, license: "ODbL-1.0" }),
  "nations-results": () => ({ name: "International Results", url: "https://github.com/martj42/international_results", license: "CC0-1.0" }),
  "open-matchday": (e) => ({ name: "open-matchday", url: e.source_url, license: "informational, non-commercial use with attribution" }),
};
const FOLDER = /^[A-Z0-9_]+_[a-z0-9-]+$/;
const text = (v) => (v === null || v === undefined ? "" : String(v));
const outcome = (h, a) => (h == null || a == null ? "" : h > a ? "H" : h < a ? "A" : "D");

export { forecastOf };

/** A cup source's match with its forecast while it is still to play (every competition has its predictions, VI-19). */
export function withForecast(match, f) {
  const played = ["finished", "awarded", "canceled"].includes(match.status) || Array.isArray(match.score) || match.score?.ft;
  return f && !played ? { ...match, forecast: forecastOf(f) } : match;
}

/**
 * A row's two sides by its own foreign keys (136, 144, VI-30): the public id of the team each FK names and that team's
 * crest reference (null without one); a side without an FK is left out, and `sides` when both are. Beside the CSV
 * line, which keeps the source's spelling: a name never chooses a crest.
 */
function ownSides(r) {
  const sides = {};
  for (const side of ["home", "away"])
    if (r[`${side}_team_public_id`]) sides[side] = { id: r[`${side}_team_public_id`], image_url: r[`${side}_image_url`] ?? null };
  return Object.keys(sides).length ? { sides } : {};
}

/** Public match id for a cup row when RDS already holds collected details (GH #376 / VI-198). */
const collectedId = (r) => (r.detail_collected && r.match_public_id ? { id: r.match_public_id } : {});

/** A row of main's catalogue tables (the source's CSV line), from typed facts; a fixture with its forecast. */
export function tableRow(r, f) {
  const row = { gw: text(r.gw), away: r.away, date: r.date ?? "", home: r.home, time: "" };
  if (r.status !== "finished") return { ...row, ...(f && { forecast: forecastOf(f) }), ...ownSides(r), ...collectedId(r) };
  const sides = {};
  for (const side of ["home", "away"])
    for (const k of ["shots", "target", "fouls", "corners", "yellow", "red", "corners_1h", "corners_2h"]) sides[`${side}_${k}`] = text(r[`${side}_${k}`]);
  return {
    ...row, source: "", ft_away: text(r.away_score), ft_home: text(r.home_score), ht_away: text(r.away_score_ht), ht_home: text(r.home_score_ht),
    ft_result: outcome(r.home_score, r.away_score), ht_result: outcome(r.home_score_ht, r.away_score_ht), goal_minutes: "", ...sides, ...ownSides(r), ...collectedId(r),
  };
}

function validate(p, spec) {
  validateParams(p, Object.keys(spec));
  for (const [k, v] of p) if (!spec[k].test(v)) reject(400, "Paramètre invalide.");
  return Object.fromEntries(p);
}

// The base commit's validator, the hash of the body: /api/cups/edition keeps it (FAILURE_MODES_OPTIMISATIONS.md GH137A-o),
// its written contract keeping a client's tag through an import that leaves the edition's bytes (test_snapshot_roles.py
// 35m–35o, test_dfb_periods.py).
function respond(req, body, family) {
  const etag = `W/"${family}-v1-${createHash("sha256").update(JSON.stringify(body)).digest("hex")}"`;
  if (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag)) return send(req, null, 200, { etag, ttl: 60 });
  return send(req, body, 200, { etag, ttl: 60 });
}

// Each other path's statements' relations (FAILURE_MODES_OPTIMISATIONS.md GH137A); the bodies and former tags are unchanged.
const CUP_BODY = ["api.cup_editions", "api.cup_table_rows", "api.match_forecasts", "api.cup_matches", "api.international_goals"];
const STANDINGS = ["api.edition_keys", "api.standing_rows", "api.standings_withheld"];
const SNAPSHOT = { native: ["api.fixtures", "api.match_rounds", "api.publication"], standings: [...STANDINGS, "api.publication"], edition: CUP_BODY };
const cup = (family, reads) => ({ family, reads, ttl: 60 });
/** The declaration of a path of this route; null for a path it does not serve. */
export function cupSpec(path, params) {
  if (path === "/api/cups/index") return cup("catalog", ["api.cup_editions"]);
  if (path === "/api/cup-index") return cup("catalog", ["api.source_revisions", "api.cup_editions", "api.cup_table_rows"]);
  if (path === "/api/cup-table") return cup("catalog", ["api.cup_table_rows", "api.match_forecasts"]);
  if (path === "/api/cup-snapshot") return cup("catalog", SNAPSHOT[params.get("kind")] ?? [...new Set(Object.values(SNAPSHOT).flat())]);
  return null;
}

const periodsOf = (m) => {
  const score = {};
  // The 90-minute score: its own columns, else the final score when the match had no extra time. With extra
  // time and no 90-minute score, regulation is unknown and `ft` is omitted (FAILURE_MODES.md §22).
  const extra = pair(m.home_score_et, m.away_score_et);
  const ft = m.home_score_90 != null ? pair(m.home_score_90, m.away_score_90) : extra ? null : pair(m.home_score, m.away_score);
  if (ft) score.ft = ft;
  if (pair(m.home_score_ht, m.away_score_ht)) score.ht = [m.home_score_ht, m.away_score_ht];
  if (extra) score.et = extra;
  if (pair(m.home_penalty_score, m.away_penalty_score)) score.p = [m.home_penalty_score, m.away_penalty_score];
  return score;
};

const openCupMatch = (m) => {
  const awarded = m.status === "awarded";
  const score = awarded ? {} : periodsOf(m);
  return {
    ...collectedId(m),
    ...(m.round != null && { round: m.round }),
    ...(m.group_name != null && { group: m.group_name }),
    ...(m.match_number != null && { num: m.match_number }),
    ...(m.date != null && { date: m.date }),
    team1: m.home,
    team2: m.away,
    ...ownSides(m),
    ...(Object.keys(score).length && { score }),
    // The source's own word for a match never played (1938 Sweden–Austria).
    ...(m.status === "canceled" && { status: "canceled" }),
    ...(awarded && {
      status: "awarded", awardScore: pair(m.home_score, m.away_score),
      ...(m.key === "france-cup:2024/2025:2024-12-21|Tours FC|FC Lorient|" && {
        awardReason: { code: "federation_decision", source: "https://www.fff.fr/article/13900-lorient-qualifie-pour-les-16es-de-finale.html" },
      }),
    }),
  };
};

const notes = (m) => [
  ...(pair(m.home_score_et, m.away_score_et) ? ["après prolongation"] : []),
  ...(pair(m.home_penalty_score, m.away_penalty_score) ? [`tirs au but ${m.home_penalty_score} – ${m.away_penalty_score}`] : []),
];

const openLigaMatch = (competition, season) => (m) => {
  const finished = m.status === "finished";
  const periods = finished && competition === "germany-cup" && ["2025/2026", "2026/2027"].includes(season) ? periodsOf(m) : {};
  return {
    ...collectedId(m),
    key: `openliga:${m.key}`, date: m.date ?? "", home: m.home, away: m.away, homeId: m.home_key, awayId: m.away_key,
    ...ownSides(m),
    score: finished ? pair(m.home_score, m.away_score) : null,
    penalties: finished ? pair(m.home_penalty_score, m.away_penalty_score) : null,
    ...(Object.keys(periods).length && { periods }),
    notes: notes(m), status: finished ? "finished" : "scheduled",
    roundName: competition === "germany-cup" ? GERMAN_ROUND_NAMES[m.round] ?? "" : "",
    round: m.round ?? "",
    group: competition === "nations-league" && m.group_name != null ? Number(m.group_name) : null,
  };
};

// A tournament of the other confederations (International Results): no league or group, its neutral grounds.
const tournamentMatch = (competition) => (m) => ({
  ...collectedId(m),
  key: `${competition}:${m.key}`, date: m.date ?? "", home: m.home, away: m.away, homeId: m.home_key, awayId: m.away_key,
  score: pair(m.home_score, m.away_score), status: "finished", neutral: m.is_neutral,
});

const nationsMatch = (m) => ({
  ...collectedId(m),
  key: `nations:${m.key}`, date: m.date ?? "", home: m.home, away: m.away, homeId: m.home_key, awayId: m.away_key,
  score: pair(m.home_score, m.away_score), status: "finished",
  league: m.group_name?.[0] ?? null, group: m.group_name ? Number(m.group_name.slice(1)) : null, round: m.round ?? "",
});

const CUP_BODY_SQL = `SELECT e.*,
  coalesce((SELECT json_agg(row_to_json(t) ORDER BY t.position)
    FROM api.cup_table_rows t
    WHERE e.format='table-v1' AND t.competition_season_id=e.competition_season_id), '[]'::json) AS table_rows,
  coalesce((SELECT json_agg(row_to_json(m) ORDER BY m.position, m.match_id)
    FROM api.cup_matches m
    WHERE e.format<>'table-v1' AND m.competition_season_id=e.competition_season_id), '[]'::json) AS match_rows,
  coalesce((SELECT json_agg(json_build_object('match_key', f.match_key, 'home_win', f.home_win, 'draw', f.draw, 'away_win', f.away_win))
    FROM api.match_forecasts f
    WHERE (e.format='table-v1' AND f.match_key IN (SELECT t.match_id FROM api.cup_table_rows t WHERE t.competition_season_id=e.competition_season_id AND t.status<>'finished' AND t.match_id IS NOT NULL))
       OR (e.format<>'table-v1' AND f.match_key IN (SELECT m.match_id FROM api.cup_matches m WHERE m.competition_season_id=e.competition_season_id AND m.status<>'finished'))), '[]'::json) AS forecasts,
  coalesce((SELECT json_agg(row_to_json(g))
    FROM api.international_goals g
    WHERE e.format<>'table-v1' AND e.kind='nations-results'
      AND g.match_key IN (SELECT m.match_id FROM api.cup_matches m WHERE m.competition_season_id=e.competition_season_id)), '[]'::json) AS goals
FROM api.cup_editions e WHERE e.competition_id=$1 AND e.season=$2`;

/** The body of a cup edition (by Vega competition id and season), or null when it was never read. */
export async function cupBody(read, competitionId, season) {
  const [e] = await read(CUP_BODY_SQL, [competitionId, season]);
  if (!e) return null;
  const source = SOURCES[e.kind](e);
  const artwork = editionArtworkFields(e.edition_emblem_url);
  const forecasts = new Map(e.forecasts.map((r) => [Number(r.match_key), r]));
  if (e.format === "table-v1") {
    const table = e.table_rows;
    const body = {
      name: e.name, season, source, ...artwork,
      results: table.filter((r) => r.status === "finished").map((r) => tableRow(r)),
      fixtures: table.filter((r) => r.status !== "finished").map((r) => tableRow(r, forecasts.get(Number(r.match_id)))),
    };
    return { body, worker: { checkedAt: iso(e.checked_at), updatedAt: iso(e.updated_at) } };
  }
  const rows = e.match_rows;
  // International Results' matches carry their scorers (§57).
  const scorers = e.kind === "nations-results" && rows.length
    ? scorersBy(e.goals, (r) => Number(r.match_key))
    : new Map();
  const each = (build) => (r) => withScorers(withForecast(build(r), forecasts.get(Number(r.match_id))), scorers.get(Number(r.match_id)));
  const body =
    e.format === "matches-v1"
      ? { name: e.name, season, matches: rows.map(each(openCupMatch)), source }
      : e.format === "rounds-v1"
        ? { competition: e.competition, season, matches: rows.map(each(openLigaMatch(e.competition, season))), source }
        : e.competition === "nations-league"
          ? { season, matches: rows.map(each(nationsMatch)), source }
          : { name: e.name, season, matches: rows.map(each(tournamentMatch(e.competition))), source };
  return { body: { ...body, ...artwork }, worker: { checkedAt: iso(e.checked_at), updatedAt: iso(e.updated_at) } };
}

async function nativeSnapshot(read, competition, season) {
  const rows = await read(
    `SELECT f.*,r.name AS round,r.playoff,(SELECT p.published_at FROM api.publication p LIMIT 1) AS published_at
     FROM api.fixtures f LEFT JOIN api.match_rounds r ON r.match_id=f.match_id
     WHERE f.league_id=$1 AND (f.season=$2 OR f.native_season=$2) ORDER BY f.day NULLS LAST,f.id`,
    [competition, season],
  );
  if (!rows.length) return null;
  const matches = rows.map((row) => {
    const f = fixture(row);
    return {
      id: f.id, season: f.season, date: f.date, time_utc: f.time_utc, status: f.status,
      home_team: f.home_team, away_team: f.away_team, league: { ...f.league, season: f.season },
      score_home: f.score_home, score_away: f.score_away,
      ...(f.score_penalty_home != null && f.score_penalty_away != null
        ? { score_penalty_home: f.score_penalty_home, score_penalty_away: f.score_penalty_away }
        : {}),
      ...editionArtworkFields(row.edition_emblem_url),
    };
  });
  const rounds = Object.fromEntries(rows.filter((r) => r.round).map((r) => [r.id, { name: r.round, playoff: r.playoff }]));
  const at = iso(rows[0].published_at);
  // Prefer the provider's edition label over the warehouse season label when both match.
  const selected = rows.find((row) => row.native_season === season) ?? rows[0];
  return { matches, rounds, ...editionArtworkFields(selected.edition_emblem_url), worker: { checkedAt: at, updatedAt: at } };
}

export function createCupRoute(read, { versioned = createDataVersions(read) } = {}) {
  return async (req, path, params) => {
    if (path === "/api/cups/edition") {
      const { competition, season } = validate(params, { competition: LEAGUE, season: YEAR });
      if (!competition || !season) reject(400, "Paramètre manquant.");
      const found = await cupBody(read, competition, season);
      if (!found) reject(404, "Compétition ou édition indisponible.");
      return respond(req, found.body, "support");
    }
    const spec = cupSpec(path, params);
    return spec ? versioned(req, params, spec, (guarded) => cupAnswer(guarded, path, params)) : null;
  };
}

/** The answer of a path of this route, read with `read`. */
async function cupAnswer(read, path, params) {
  {
    if (path === "/api/cups/index") {
      validate(params, {});
      const rows = await read("SELECT competition_id,competition,name,season,format,kind,source_url,data_url,logo_url FROM api.cup_editions ORDER BY competition_id,season");
      const cups = new Map();
      for (const e of rows) {
        const cup = cups.get(e.competition_id) ?? { id: e.competition_id, key: e.competition, seasons: [] };
        // The latest edition names the cup and its source; the competition's own verified logo, when it has one (§22).
        cups.set(e.competition_id, { ...cup, name: e.name ?? e.competition, format: e.format, source: SOURCES[e.kind](e), seasons: [...cup.seasons, e.season],
          ...(e.logo_url && { imageUrl: e.logo_url }) });
      }
      return { cups: [...cups.values()] };
    }
    if (path === "/api/cup-index") {
      // main's catalogue of complementary competitions; the cup worker's own index is retired.
      const p = validate(params, { kind: /^(supplemental|worker)$/ });
      if (p.kind !== "supplemental") reject(404, "Donnée indisponible.");
      const [{ revision, editions }] = await read(
        `SELECT
           (SELECT row_to_json(r) FROM api.source_revisions r WHERE r.source='open-matchday' LIMIT 1) AS revision,
           coalesce((SELECT json_agg(row_to_json(e) ORDER BY e.competition, e.season) FROM (
             SELECT e.competition,e.name,e.season,e.logo_url,e.competition_id,
               (SELECT count(*) FILTER(WHERE t.status='finished')::int FROM api.cup_table_rows t WHERE t.competition_season_id=e.competition_season_id) AS results,
               (SELECT count(*) FILTER(WHERE t.status<>'finished')::int FROM api.cup_table_rows t WHERE t.competition_season_id=e.competition_season_id) AS fixtures
             FROM api.cup_editions e WHERE e.kind='open-matchday'
           ) e), '[]'::json) AS editions`,
      );
      if (!revision && !editions.length) reject(404, "Donnée indisponible.");
      return {
        meta: {
          terms: "https://github.com/oladeeayo/open-matchday/blob/master/DISCLAIMER.md",
          usage: revision?.license ?? "informational, non-commercial use with attribution",
          source: revision?.url ?? "https://github.com/oladeeayo/open-matchday",
          retrieved_at_utc: isoTs(revision?.retrieved_at),
          source_generated_at_utc: revision?.revision ?? null,
        },
        competitions: editions.map((e) => ({
          name: e.name, folder: e.competition, season: e.season,
          tables: { goals: { rows: 0 }, results: { rows: e.results }, fixtures: { rows: e.fixtures } }, country_code: e.competition.split("_")[0],
          // The edition's own competition's verified logo (its FK), additive (§22).
          ...(e.logo_url && { image_url: e.logo_url }),
          // The edition's competition, by the id /api/cups/index gives it (its FK): the site opens either id (VI-30).
          competition_id: e.competition_id,
        })),
      };
    }
    if (path === "/api/cup-table") {
      const p = validate(params, { competition: FOLDER, season: YEAR, kind: /^(results|fixtures)$/ });
      if (!p.competition || !p.season || !p.kind) reject(400, "Paramètre manquant.");
      const [{ rows, forecasts: forecastRows }] = await read(
        `WITH t AS MATERIALIZED (
           SELECT * FROM api.cup_table_rows WHERE competition=$1 AND season=$2 ORDER BY position
         )
         SELECT
           coalesce((SELECT json_agg(row_to_json(t) ORDER BY t.position) FROM t), '[]'::json) AS rows,
           coalesce((SELECT json_agg(json_build_object('match_key', f.match_key, 'home_win', f.home_win, 'draw', f.draw, 'away_win', f.away_win))
             FROM api.match_forecasts f
             WHERE $3::boolean AND f.match_key IN (SELECT match_id FROM t WHERE status<>'finished' AND match_id IS NOT NULL)), '[]'::json) AS forecasts`,
        [p.competition, p.season, p.kind === "fixtures"],
      );
      if (!rows.length) reject(404, "Donnée indisponible.");
      const kept = rows.filter((r) => (p.kind === "results") === (r.status === "finished"));
      const forecasts = p.kind === "fixtures" ? new Map(forecastRows.map((r) => [Number(r.match_key), r])) : new Map();
      return kept.map((r) => tableRow(r, forecasts.get(Number(r.match_id))));
    }
    if (path === "/api/cup-snapshot") {
      const p = validate(params, { competition: LEAGUE, season: YEAR, kind: /^(native|standings|edition)$/ });
      if (!p.competition || !p.season || !p.kind) reject(400, "Paramètre manquant.");
      let body = null;
      if (p.kind === "native") body = await nativeSnapshot(read, p.competition, p.season);
      else if (p.kind === "standings") {
        const table = await standingsBody(read, p.competition, p.season).catch((error) => (error.status === 404 ? null : Promise.reject(error)));
        if (table) {
          const [state] = await read("SELECT published_at FROM api.publication");
          const { competition, source, tables } = table;
          body = { competition, source, tables, worker: { checkedAt: iso(state?.published_at), updatedAt: table.fetchedAt } };
        }
      } else {
        const found = await cupBody(read, p.competition, p.season);
        if (found) body = { ...found.body, worker: found.worker };
      }
      if (!body) reject(404, "Donnée indisponible.");
      return body;
    }
    return null;
  }
}
