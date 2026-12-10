import {
  filterAppearances,
  isNumber,
  normalizeText,
  csvString,
  compareText,
} from "../model.js";
import {
  advancedTest,
  canonicalPositionLine,
  EMPTY_ADVANCED,
  CONDITION_METRICS,
} from "./advanced-filters.js";
import { SEASON_METRICS, seasonMetric } from "./season-player.js";
import { playerSearchAliases } from "./player-aliases.js";

export const DIRECTORY_FIELDS = [
  ["matches", "Matchs"],
  ["minutes", "Min. moy."],
  ["grade", "Note /10"],
  ["goals", "Buts"],
  ["assists", "PD"],
  ["xg", "xG"],
  ["xa", "xA"],
  ["chancesCreated", "Occ. créées"],
  ["defensiveActions", "Défense"],
  ["saves", "Arrêts"],
  ["goalsPrevented", "Buts évités"],
];

/** Contextual criteria define the sample; numeric thresholds never select matches. */
export function playerDirectoryScope(rows, season, filters, matches) {
  const context = {
    ...filters.advanced,
    positions: [],
    grade: null,
    minScore: null,
    conditions: [],
  };
  const sample = filterAppearances(rows, {
    ...filters,
    season,
    query: "",
    minutes: 0,
    test: advancedTest(context, matches),
  });
  const leagues = new Set(filters.leagues || []);
  return leagues.size
    ? sample.filter((row) => leagues.has(row.leagueId))
    : sample;
}

export function playerAverage(profile, basis) {
  const position = {
    G: 11,
    D: 31,
    M: 61,
    AM: 81,
    A: 91,
  }[canonicalPositionLine(profile.role)];
  return {
    id: profile.id,
    playerId: profile.id,
    name: profile.name,
    imageUrl: profile.imageUrl,
    team: profile.teams.join(" · "),
    league: profile.leagues.join(" · "),
    position: profile.role?.label || "—",
    positionId: position ?? null,
    matches: profile.matches,
    minutes: profile.matches
      ? profile.minutes / profile.matches
      : profile.unknownMinutes
        ? null
        : 0,
    grade: profile.grade,
    ...Object.fromEntries(
      Object.keys(SEASON_METRICS).map((key) => [
        key,
        seasonMetric(profile, key, basis).value,
      ]),
    ),
    // Goals minus xG on the matches that know both (VI-23 B2); the totals keep their own.
    finishingDelta: seasonMetric(profile, "finishing", basis).value,
    totals: {
      goals: profile.stats.goals?.count ? profile.stats.goals.sum : null,
      assists: profile.stats.assists?.count ? profile.stats.assists.sum : null,
      xg: profile.stats.xg?.count ? profile.stats.xg.sum : null,
    },
    profile,
  };
}

export function filterPlayerAverages(rows, filters) {
  const test = advancedTest(
    {
      ...EMPTY_ADVANCED,
      positions: filters.advanced.positions,
    },
    new Map(),
  );
  return rows.filter(
    (row) =>
      (filters.minutes === 0 ||
        (isNumber(row.minutes) && row.minutes >= filters.minutes)) &&
      (!isNumber(filters.advanced.grade) ||
        (isNumber(row.grade) && row.grade >= filters.advanced.grade)) &&
      (!isNumber(filters.advanced.minScore) ||
        (isNumber(row.score) && row.score >= filters.advanced.minScore)) &&
      filters.advanced.conditions.every(
        ({ key, min }) => isNumber(row[key]) && row[key] >= min,
      ) &&
      (!test || test(row)),
  );
}

export function searchPlayerAverages(rows, query) {
  const needle = normalizeText(query).trim();
  return needle
    ? rows.filter((row) =>
        normalizeText(
          [
            row.name,
            row.team,
            row.league,
            ...playerSearchAliases(row.playerId || row.id),
          ].join(" "),
        ).includes(needle),
      )
    : rows;
}

export function sortPlayerAverages(rows, { key, direction }) {
  const sign = direction === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    if (key === "name")
      return (
        sign * compareText(a.name, b.name) ||
        compareText(a.playerId, b.playerId)
      );
    if (!isNumber(a[key]))
      return isNumber(b[key]) ? 1 : compareText(a.name, b.name);
    if (!isNumber(b[key])) return -1;
    return (
      sign * (a[key] - b[key]) ||
      compareText(a.name, b.name) ||
      compareText(a.playerId, b.playerId)
    );
  });
}

export function directoryCSV(rows, basis, columns) {
  const metrics = [
    ...new Set([
      ...(columns
        ? columns.filter((key) => SEASON_METRICS[key])
        : [
            ...DIRECTORY_FIELDS.slice(3).map(([key]) => key),
            ...CONDITION_METRICS.map(([key]) => key),
          ]),
    ]),
  ];
  const fields = [
    "playerId",
    "name",
    "clubs",
    "position",
    "matches",
    "meanMinutes",
    "seasonGrade",
    "basis",
    ...metrics.flatMap((key) => [key, key + "_observed_matches"]),
  ];
  return csvString(
    fields,
    rows.map((row) => [
      row.playerId,
      row.name,
      row.team,
      row.position,
      row.matches,
      row.minutes,
      row.grade,
      basis,
      ...metrics.flatMap((key) => [
        row[key],
        row.profile.stats[key]?.count ?? row.profile.ratios[key]?.count ?? 0,
      ]),
    ]),
  );
}
