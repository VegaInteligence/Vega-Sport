/**
 * GET /api/read/archive and GET /api/archives/index — the historical archives, same
 * parameters and same bodies as relational-archives.js and the archive catalogue of
 * main, read from api.archive_matches, api.archive_goals and api.archive_editions
 * (025), which vega/archives.py fills from main's own builders and shared/archive.js.
 *
 * Differences with the legacy read, by construction (listed for the parity
 * comparison):
 * - a goal's `team` is the name of the side it designates and its `match` label is the
 *   match's own ("<team1> vs. <team2> h:a"); `date` is the match date; `sourceSeason`
 *   is not kept;
 * - `meta.version` hashes the season's archive version and the source revisions;
 * - the indexes count the typed rows (no file paths, sizes or checksums; the goals index
 *   counts the editions and matches the goals are attached to).
 * /api/archives/season (whole source documents) is not served: the manifest declares
 * boundedArchive, so the site reads pages.
 */
import { createHash } from "node:crypto";
import { matchesEtag, reject, send, validateParams } from "../http.mjs";
import { createDataVersions } from "../data-versions.mjs";
import { readPageArgs } from "../publication.mjs";
import { editionArtworkFields } from "../edition-artwork.mjs";

const hash = (value) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
const normalizeText = (value) =>
  String(value ?? "")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLocaleLowerCase("fr");
const norm = (column) => `regexp_replace(normalize(lower(coalesce(${column},'')),NFD),'[̀-ͯ]','','g')`;
const pair = (a, b) => (a != null && b != null ? [a, b] : null);

/** The notes of shared/openfootball-history.js and shared/archive.js, from typed columns. */
export function archiveNotes(m) {
  const notes = [];
  if (m.home_score_et != null && m.away_score_et != null) notes.push("après prolongation");
  if (m.home_penalty_score != null && m.away_penalty_score != null) notes.push(`tirs au but ${m.home_penalty_score} – ${m.away_penalty_score}`);
  else if (m.decided_on_penalties) notes.push("tirs au but");
  if (m.status === "canceled") notes.push("Rencontre non disputée" + (m.note ? ` : ${m.note}` : ""));
  if (m.is_neutral) notes.push("terrain neutre");
  return notes;
}

export function archiveListing(m) {
  return {
    key: m.key,
    competitionId: m.competition_id,
    competition: m.competition,
    country: m.country,
    date: m.date || "",
    dateNote: Boolean(m.date_unverified),
    round: m.round || "",
    team1: m.team1 || "",
    team2: m.team2 || "",
    score: [m.home_score ?? null, m.away_score ?? null],
    notes: archiveNotes(m),
    hasGoals: m.goal_count > 0,
    goalCount: m.goal_count,
  };
}

const goal = (g, m) => ({
  date: m.date || "",
  match: `${m.team1 || ""} vs. ${m.team2 || ""} ${m.home_score ?? ""}:${m.away_score ?? ""}`,
  minute: g.minute ?? "",
  player: g.player ?? "",
  score: pair(g.score_home, g.score_away) ?? [null, null],
  ...(g.score_disagreement ? { scoreDisagreement: true } : {}),
  team: g.team ?? "",
});

const metaSql = `SELECT
  (SELECT version FROM api.versions WHERE resource_kind='archive_season' AND resource_id=$1::int) AS version,
  (SELECT coalesce(json_agg(r ORDER BY r.source),'[]'::json) FROM api.source_revisions r WHERE r.source IN ('results','goals')) AS sources,
  EXISTS(SELECT 1 FROM api.archive_matches WHERE season=$2) AS present`;

function buildArchiveMeta(season, row) {
  const sources = Object.fromEntries((row.sources || []).map((s) => [s.source, { digest: s.revision, publishedAt: s.retrieved_at }]));
  return {
    version: hash(["edition-artwork", season, String(row.version ?? 0), sources]),
    sourceDigests: Object.fromEntries(Object.entries(sources).map(([k, v]) => [k, v.digest])),
    sources,
  };
}

async function archiveMeta(read, season) {
  const [row] = await read(metaSql, [Number(season.slice(0, 4)), season]);
  if (!row?.present) reject(404, "Archive introuvable.");
  return buildArchiveMeta(season, row);
}

const OVERVIEW_SELECT = `(SELECT coalesce(json_agg(json_build_object('id',e.id,'name',e.name,'country',e.country,'emblem',e.edition_emblem_url,
    'matches',(SELECT count(*) FROM m WHERE m.competition_id=e.id),
    'withGoals',(SELECT count(*) FROM m WHERE m.competition_id=e.id AND m.goal_count>0),
    'goals',(SELECT coalesce(sum(goal_count),0) FROM m WHERE m.competition_id=e.id)) ORDER BY e.position),'[]'::json)
  FROM ed e) AS competitions,
  json_build_object('matches',(SELECT count(*) FROM m),
    'results',(SELECT count(*) FROM m WHERE home_score IS NOT NULL AND away_score IS NOT NULL),
    'withGoals',(SELECT count(*) FROM m WHERE goal_count>0),'goals',(SELECT coalesce(sum(goal_count),0) FROM m),
    'competitions',(SELECT count(*) FROM ed)) AS summary`;

export async function archiveRead(req, params, read) {
  validateParams(params, ["season", "competition", "q", "page", "limit", "match", "version"]);
  const season = params.get("season"),
    competition = params.get("competition") || "all",
    q = (params.get("q") || "").trim(),
    matchKey = params.get("match");
  if (!/^\d{4}(?:\/\d{4})?$/.test(season || "")) reject(400, "Saison invalide.");
  if (competition.length > 160 || /[\u0000-\u001f]/.test(competition)) reject(400, "Compétition invalide.");
  if (q.length > 100 || /[\u0000-\u001f]/.test(q)) reject(400, "Recherche invalide.");
  if (matchKey !== null && (!matchKey || matchKey.length > 256 || /[\u0000-\u001f]/.test(matchKey))) reject(400, "Match invalide.");
  if (params.has("version") && !/^[a-f0-9]{64}$/.test(params.get("version"))) reject(400, "Publication invalide.");
  const paging = readPageArgs(params, 50);
  const seasonYear = Number(season.slice(0, 4));
  const meta = await archiveMeta(read, season);
  if (params.has("version") && params.get("version") !== meta.version) reject(409, "Les archives ont été actualisées. Rechargez la première page.");
  const etag = `W/"archive-v2-${hash([meta.version, [...params].sort(([a], [b]) => a.localeCompare(b))])}"`;
  if (!matchKey && (req.method === "HEAD" || matchesEtag(req.headers.get("if-none-match"), etag))) return send(req, null, 200, { etag, ttl: 3600 });
  const verifySameVersion = (snap) => {
    if (buildArchiveMeta(season, snap).version !== meta.version)
      reject(409, "Les archives ont été actualisées. Rechargez la première page.");
  };
  if (matchKey) {
    // Single atomic CTE snapshot: overview + match + goals + version check (PERF-API-3: 4 -> 2 queries).
    const [snap] = await read(
      `WITH snap AS (
         SELECT (SELECT version FROM api.versions WHERE resource_kind='archive_season' AND resource_id=$2::int) AS version,
                (SELECT coalesce(json_agg(r ORDER BY r.source),'[]'::json) FROM api.source_revisions r WHERE r.source IN ('results','goals')) AS sources
       ),
       m AS MATERIALIZED (SELECT * FROM api.archive_matches WHERE season=$1),
       ed AS MATERIALIZED (SELECT * FROM api.archive_editions WHERE season=$1),
       picked AS (
         SELECT to_json(x) AS match,
                (SELECT coalesce(json_agg(g ORDER BY g.seq),'[]'::json) FROM api.archive_goals g
                 WHERE g.season_id=x.season_id AND g.match_id=x.match_id) AS goals
         FROM m x WHERE x.key=$3 OR EXISTS(SELECT 1 FROM api.archive_match_aliases a
           WHERE a.season_id=x.season_id AND a.match_id=x.match_id AND ($3=a.former_key OR $3=a.former_public_id))
         LIMIT 1
       )
       SELECT snap.version, snap.sources, ${OVERVIEW_SELECT},
              (SELECT match FROM picked) AS match,
              (SELECT goals FROM picked) AS goals
       FROM snap`,
      [season, seasonYear, matchKey],
    );
    verifySameVersion(snap);
    if (!snap?.goals?.length) reject(404, "Aucun but archivé pour ce match.");
    const competitions = snap.competitions.map(({ emblem, ...edition }) => ({ ...edition, ...editionArtworkFields(emblem) }));
    const { hasGoals, goalCount, ...listing } = archiveListing(snap.match);
    const data = {
      season,
      competitions,
      summary: snap.summary,
      match: { ...listing, goals: snap.goals.map((g) => goal(g, snap.match)) },
      matches: [],
    };
    return send(req, { data, meta }, 200, { etag, ttl: 3600, maxBytes: 512 * 1024 });
  }
  const needle = normalizeText(q).trim();
  const filter = `($2='all' OR m.competition_id=$2) AND ($3='' OR position($3 IN ${norm("m.team1||' '||m.team2")})>0
     OR EXISTS(SELECT 1 FROM api.archive_goals g WHERE g.season_id=m.season_id AND g.match_id=m.match_id AND position($3 IN ${norm("g.player")})>0)
     OR EXISTS(SELECT 1 FROM api.archive_match_aliases a WHERE a.season_id=m.season_id AND a.match_id=m.match_id
          AND position($3 IN ${norm("a.former_home||' '||a.former_away")})>0))`;
  // Single atomic CTE snapshot: overview + total + clamped page + version check (PERF-API-3: 5 -> 2 queries).
  const [snap] = await read(
    `WITH snap AS (
       SELECT (SELECT version FROM api.versions WHERE resource_kind='archive_season' AND resource_id=$4::int) AS version,
              (SELECT coalesce(json_agg(r ORDER BY r.source),'[]'::json) FROM api.source_revisions r WHERE r.source IN ('results','goals')) AS sources
     ),
     m AS MATERIALIZED (SELECT * FROM api.archive_matches WHERE season=$1),
     ed AS MATERIALIZED (SELECT * FROM api.archive_editions WHERE season=$1),
     filtered AS MATERIALIZED (SELECT m.* FROM m WHERE ${filter}),
     stats AS (SELECT count(*)::int AS total, greatest(1, ceil(count(*)::numeric / $5::int)::int) AS pages FROM filtered),
     paged AS (
       SELECT f.* FROM filtered f
       ORDER BY f.position
       LIMIT $5::int OFFSET (SELECT (least($6::int, pages) - 1) * $5::int FROM stats)
     )
     SELECT snap.version, snap.sources, stats.total, stats.pages, least($6::int, stats.pages)::int AS page,
            ${OVERVIEW_SELECT},
            coalesce((SELECT json_agg(p ORDER BY p.position) FROM paged p), '[]'::json) AS rows
     FROM snap, stats`,
    [season, competition, needle, seasonYear, paging.limit, paging.page],
  );
  verifySameVersion(snap);
  const competitions = snap.competitions.map(({ emblem, ...edition }) => ({ ...edition, ...editionArtworkFields(emblem) }));
  const total = snap.total, pages = snap.pages, page = snap.page;
  const data = { season, competitions, summary: snap.summary, matches: (snap.rows || []).map(archiveListing) };
  const pagination = { total, pages, page, limit: paging.limit, hasMore: page < pages, version: meta.version };
  return send(req, { data, meta, pagination }, 200, { etag, ttl: 3600, maxBytes: 512 * 1024 });
}

const SOURCE_FIELDS = ["name", "url", "license", "revision"];
const source = (s) => Object.fromEntries(SOURCE_FIELDS.filter((k) => s[k] != null).map((k) => [k, s[k]]));

// GET /api/archives/index's statements' relations (FAILURE_MODES_OPTIMISATIONS.md GH137A); its body and former tag unchanged.
export const INDEX_SPEC = { family: "catalog", ttl: 60, reads: ["api.source_revisions", "api.archive_result_seasons", "api.archive_goal_seasons"] };

export async function archiveIndex(params, read) {
  validateParams(params, ["kind"]);
  const kind = params.get("kind");
  if (!["results", "goals"].includes(kind || "")) reject(400, "Paramètre invalide.");
  // In the archive index's order (its position), as main lists them.
  const sources = await read("SELECT * FROM api.source_revisions ORDER BY position NULLS LAST,source");
  const main = sources.find((s) => s.source === kind);
  if (!main) reject(404, "Donnée indisponible.");
  // The seasons' counts are precomputed (agg.archive_seasons, refreshed by the worker's
  // daily pass): counting them here read the whole archive on every request.
  let body;
  if (kind === "results") {
    const seasons = await read(`SELECT season AS id,competitions,matches,results,unplayed,unverified_dates AS "unverifiedDates"
      FROM api.archive_result_seasons ORDER BY season DESC`);
    body = {
      schemaVersion: 1,
      source: {
        ...source(main),
        ...(main.archive_sha256 && { archiveSha256: main.archive_sha256 }),
        ...(main.coverage && { coverage: main.coverage }),
        additionalSources: sources
          .filter((s) => s.source.startsWith("results/"))
          .map((s) => ({ ...source(s), ...(s.archive_sha256 && { archiveSha256: s.archive_sha256 }), ...(s.coverage && { coverage: s.coverage }) })),
      },
      seasons,
    };
  } else {
    const seasons = await read(`SELECT season AS id,competitions,events,matches,score_disagreements AS "scoreDisagreements",
      latest_event::text AS "latestEvent" FROM api.archive_goal_seasons ORDER BY season DESC`);
    body = { schemaVersion: 1, source: { ...source(main), ...(main.coverage && { coverage: main.coverage }) }, seasons };
  }
  return body;
}

export function createArchiveRoute(read, { versioned = createDataVersions(read) } = {}) {
  return async (req, path, params) => {
    if (path === "/api/read/archive") return archiveRead(req, params, read);
    if (path === "/api/archives/index") return versioned(req, params, INDEX_SPEC, (guarded) => archiveIndex(params, guarded));
    return null;
  };
}
