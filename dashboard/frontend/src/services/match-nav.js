/* The match page's previous / next and its round picker: the competition season's fixtures,
 * grouped by round in kick-off order. One read of the season's fixtures (/api/fixtures/season, shared with the
 * « Classement »; its pages by 50 when the API does not serve it). A row of the native API carries its round
 * (`round_name`, null without one): /api/matchdays, built from the same fixtures, names no round it lacks, and is not
 * asked. A row without the field (the football client's snapshot, an older server's pages) takes its round from
 * /api/matchdays as before (FAILURE_MODES_OPTIMISATIONS.md GH129-e, GH129-n). */
import { readPages } from "../season_data.js";
import { completeFixtures } from "./fixture-pages.js";
import { json } from "./resources.js";
import { matchdayGroups, roundLabel } from "./competition-matchdays.js";

const side = (team, score) => ({
  id: team?.id,
  name: team?.name || "",
  imageUrl: team?.imageUrl ?? team?.image_url,
  score: score ?? team?.score ?? null,
});

/** A fixture row of the API (or an already normalised match) in one shape. */
export function navMatch(row) {
  return {
    id: row.id,
    date: row.date,
    timeUtc: row.time_utc || row.timeUtc || null,
    status: row.status || (row.finished === false ? "not_started" : "finished"),
    round:
      row.round_name != null && String(row.round_name).trim()
        ? {
            name: String(row.round_name).trim(),
            playoff: row.has_playoff === true,
          }
        : null,
    home: side(row.home_team || row.home, row.score_home),
    away: side(row.away_team || row.away, row.score_away),
  };
}

/** The season's fixtures with their rounds, or an empty list when there is none to read. */
export async function loadMatchNav(f, { league, season }, { signal } = {}) {
  const cached = f.client.fixtures?.get(`${league}:${season}`);
  const rows = (
    Array.isArray(cached?.matches)
      ? cached.matches
      : await completeFixtures(
          { league, season },
          { signal, manifest: f.manifest, nav: true },
        )
  ).filter((row) => row?.id);
  const matches = rows.map(navMatch);
  const rounds = {
    ...(cached?.rounds || {}),
    ...Object.fromEntries(
      matches.filter((m) => m.round).map((m) => [m.id, m.round]),
    ),
  };
  if (
    rows.some((row) => !rounds[row.id] && !Object.hasOwn(row, "round_name"))
  ) {
    const published = await json(
      `/api/matchdays?competition=${encodeURIComponent(league)}&season=${encodeURIComponent(season)}`,
      { signal },
    ).catch((error) => {
      if (error.name === "AbortError") throw error;
      return { matches: {} };
    });
    for (const [id, round] of Object.entries(published.matches || {}))
      rounds[id] ||= round;
  }
  return { matches, rounds };
}

/**
 * Unpinned MatchNav recovery after a mid-session 409 PUBLICATION_CHANGED (PL-75):
 * reads the latest publication from /api/fixtures without pinning a stale manifest generation
 * and returns `{ matches, rounds }` for local component fallback state (never caching under N).
 */
export async function recoverMatchNavUnpinned({ league, season }, { signal } = {}) {
  const pages = await readPages("/api/fixtures", { league, season, status: "all" }, fetch, { signal });
  const byId = new Map();
  for (const page of pages) {
    for (const row of page?.matches || []) {
      if (typeof row?.id === "string" && row.id) {
        const value = !row.league && page.league ? { ...row, league: page.league } : row;
        byId.set(row.id, value);
      }
    }
  }
  const rows = [...byId.values()];
  const matches = rows.map(navMatch);
  const rounds = Object.fromEntries(matches.filter((m) => m.round).map((m) => [m.id, m.round]));
  if (rows.some((row) => !rounds[row.id] && !Object.hasOwn(row, "round_name"))) {
    const published = await json(
      `/api/matchdays?competition=${encodeURIComponent(league)}&season=${encodeURIComponent(season)}`,
      { signal },
    ).catch((error) => {
      if (error.name === "AbortError") throw error;
      return { matches: {} };
    });
    for (const [id, round] of Object.entries(published.matches || {})) rounds[id] ||= round;
  }
  return { matches, rounds };
}

const sideKey = (side) => side?.id || side?.name || null;
const sides = (match) => [
  sideKey(match.home || match.home_team),
  sideKey(match.away || match.away_team),
];
const kickoff = (match) => {
  const value = Date.parse(match.timeUtc || match.time_utc || match.date || "");
  return Number.isFinite(value) ? value : Infinity;
};
const byKickoff = (a, b) => kickoff(a) - kickoff(b);

/**
 * A league's rounds to come, read from the dates (FAILURE_MODES § 73, GH #404). The provider names the round of played
 * matches only: without this the picker stopped at the last round played (11 of Ligue 1's 34). Only for a league (every
 * named round a number, no play-off), whose named rounds hold `size` matches between `2 × size` clubs. Walking round
 * numbers sequentially `1 .. 2 × (clubs - 1)`, partial rounds at or before the current slot take a match to come of two
 * clubs they lack when that match is the next of both (future advance rounds like LaLiga J23 wait until their own slot
 * so they never steal earlier rounds' fixtures). Missing slots take `size` matches by kick-off, each club once; at the
 * first slot that does not, inference stops and the rest stays unnamed (out of the picker, as before).
 */
export function inferRounds(groups) {
  const unknown = groups.find((group) => group.key === "unknown");
  const named = groups.filter((group) => group.key !== "unknown");
  if (
    !unknown ||
    !named.length ||
    !named.every((g) => !g.playoff && /^\d+$/.test(g.name))
  )
    return groups;
  const size = Math.max(...named.map((group) => group.matches.length));
  const clubs = new Set(named.flatMap((group) => group.matches.flatMap(sides)));
  if (size < 2 || clubs.has(null) || clubs.size !== 2 * size) return groups;
  const maxRounds = 2 * (clubs.size - 1);
  let rest = [...unknown.matches].sort(byKickoff);
  // Merge equivalent numeric labels ("02" and "2") under their canonical integer key so no named fixture is ever dropped.
  const byNumber = new Map();
  for (const group of named) {
    const num = Number(group.name);
    const existing = byNumber.get(num);
    if (existing) {
      existing.matches.push(...group.matches);
      existing.matches.sort(byKickoff);
      existing.firstTime = kickoff(existing.matches[0]);
      if (group.name === String(num)) {
        existing.key = group.key;
        existing.name = group.name;
        existing.label = group.label;
      }
    } else {
      const sorted = [...group.matches].sort(byKickoff);
      byNumber.set(num, {
        ...group,
        key: `regular:${num}`,
        name: String(num),
        label: roundLabel(String(num)),
        matches: sorted,
        firstTime: kickoff(sorted[0]),
      });
    }
  }
  const minNamed = Math.min(...byNumber.keys());
  const maxNamed = Math.max(...byNumber.keys());
  const limit = Math.max(maxRounds, maxNamed);
  // Earliest kick-off of a complete named round strictly after `n` (or of `minNamed` for missing leading slots):
  // prevents inferring future fixtures into an absent historical leading or middle round.
  const laterCompleteTime = (n) => {
    let earliest = n < minNamed ? byNumber.get(minNamed).firstTime : Infinity;
    for (const [k, g] of byNumber) {
      if (k > n && g.matches.length >= size && g.firstTime < earliest) {
        earliest = g.firstTime;
      }
    }
    return earliest;
  };
  const fillGroup = (group) => {
    if (group.matches.length >= size) return false;
    const seen = new Set(group.matches.flatMap(sides));
    let any = false;
    for (let added = true; added && group.matches.length < size;) {
      added = false;
      const next = new Map();
      for (const match of rest)
        for (const club of sides(match))
          if (!next.has(club)) next.set(club, match);
      for (const club of clubs) {
        const match = next.get(club);
        if (seen.has(club) || !match) continue;
        const [home, away] = sides(match);
        if (
          !clubs.has(home) ||
          !clubs.has(away) ||
          seen.has(home) ||
          seen.has(away) ||
          next.get(home) !== match ||
          next.get(away) !== match
        )
          continue;
        group.matches.push(match);
        group.matches.sort(byKickoff);
        seen.add(home);
        seen.add(away);
        rest = rest.filter((m) => m !== match);
        added = true;
        any = true;
        break;
      }
    }
    if (any) group.firstTime = kickoff(group.matches[0]);
    return any;
  };
  // Only fill partial rounds at or before `upTo` so future named advance rounds (e.g. LaLiga J23
  // played early in December) never steal upcoming fixtures from earlier un-inferred rounds (GH #404).
  const fillUpTo = (upTo) => {
    for (let progress = true; progress;) {
      progress = false;
      for (let k = 1; k <= upTo; k++) {
        const group = byNumber.get(k);
        if (group && group.matches.length < size && fillGroup(group)) {
          progress = true;
        }
      }
    }
  };
  for (let n = 1; n <= limit; n++) {
    fillUpTo(n);
    if (byNumber.has(n)) continue;
    // Never invent speculative new rounds past 2*(clubs-1) (e.g. post-split fixtures in 12-club 33-round leagues),
    // while still completing in-progress named rounds above maxRounds (e.g. round 25 in Scotland/Switzerland).
    if (n > maxRounds) break;
    const blockedByLater = laterCompleteTime(n);
    if (blockedByLater < Infinity && (!rest.length || kickoff(rest[0]) >= blockedByLater))
      continue;
    if (rest.length < size) break;
    const chunk = rest.slice(0, size);
    const seen = new Set(chunk.flatMap(sides));
    if (seen.size !== clubs.size || [...seen].some((club) => !clubs.has(club)))
      break;
    const name = String(n);
    byNumber.set(n, {
      key: `regular:${name}`,
      name,
      playoff: false,
      label: roundLabel(name),
      inferred: true,
      matches: chunk,
      firstTime: kickoff(chunk[0]),
    });
    rest = rest.slice(size);
    fillUpTo(n);
  }
  const out = [...byNumber.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([, group]) => group);
  return rest.length ? [...out, { ...unknown, matches: rest }] : out;
}

const midnight = (m) => /T00:00(:00(\.0+)?)?Z$/.test(m.timeUtc || "");
/** The provider's matches whose time is not set yet carry midnight UTC (« 02:00 » in Paris): a midnight kick-off shared
 * by five matches or more is a date without its time, shown « à venir » (§ 73). One real kick-off at midnight UTC (an
 * evening match in the Americas) keeps its time. */
export function withoutUnsetTimes(matches) {
  const count = new Map();
  for (const m of matches)
    if (midnight(m)) count.set(m.timeUtc, (count.get(m.timeUtc) || 0) + 1);
  return matches.map((m) =>
    midnight(m) && count.get(m.timeUtc) >= 5 ? { ...m, timeUtc: null } : m,
  );
}

/** Rounds in order, each with its matches by kick-off (times not set yet left out); a league's rounds to come read from
 * the dates (inferRounds); unnamed rounds left out. */
export function navRounds(value) {
  if (!value?.matches?.length) return [];
  return inferRounds(
    matchdayGroups(withoutUnsetTimes(value.matches), value.rounds),
  ).filter((group) => group.key !== "unknown");
}

/** The current match's round and its neighbours across the season's order. */
export function navPosition(groups, id) {
  const order = groups.flatMap((group) =>
    group.matches.map((match) => ({ match, group })),
  );
  const at = order.findIndex((item) => item.match.id === id);
  if (at < 0 || order.length < 2) return null;
  return {
    group: order[at].group,
    previous: order[at - 1]?.match || null,
    next: order[at + 1]?.match || null,
  };
}

const fold = (text) =>
  String(text || "")
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase();

/** The season's matches of a club whose name holds the query (accents and case ignored). */
export function navSearch(groups, query) {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  return groups.flatMap((group) =>
    group.matches
      .filter((match) => {
        const names = fold(`${match.home.name} ${match.away.name}`);
        return words.every((word) => names.includes(word));
      })
      .map((match) => ({ match, group })),
  );
}
