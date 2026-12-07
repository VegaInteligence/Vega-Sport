/* The match page's previous / next and its round picker: the competition season's fixtures,
 * grouped by round in kick-off order. One read of the season's fixtures (/api/fixtures/season, shared with the
 * « Classement »; its pages by 50 when the API does not serve it). A row of the native API carries its round
 * (`round_name`, null without one): /api/matchdays, built from the same fixtures, names no round it lacks, and is not
 * asked. A row without the field (the football client's snapshot, an older server's pages) takes its round from
 * /api/matchdays as before (FAILURE_MODES_OPTIMISATIONS.md GH129-e, GH129-n). */
import { readPages } from "../season_data.js";
import { completeFixtures, normalizeFixtureSeason } from "./fixture-pages.js";
import { json } from "./resources.js";
import { matchdayGroups, roundLabel, withWeeklyMatchdays } from "./competition-matchdays.js";

const finiteXg = (value) => (typeof value === "number" && Number.isFinite(value) ? value : null);

const side = (team, score, xg) => ({
  id: team?.id,
  name: team?.name || "",
  imageUrl: team?.imageUrl ?? team?.image_url,
  score: score ?? team?.score ?? null,
  xg: finiteXg(xg) ?? finiteXg(team?.xg),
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
    home: side(row.home_team || row.home, row.score_home, row.xg_home),
    away: side(row.away_team || row.away, row.score_away, row.xg_away),
    ...(row.forecast && { forecast: row.forecast }),
    ...(row.rates && { rates: row.rates }),
  };
}

/** The season's fixtures with their rounds, or an empty list when there is none to read. */
export async function loadMatchNav(f, { league, season: rawSeason }, { signal } = {}) {
  const season = normalizeFixtureSeason(rawSeason);
  const cached = f.client.fixtures?.get(`${league}:${season}`) || f.client.fixtures?.get(`${league}:${rawSeason}`);
  // Reuse cached competition fixtures unless navSeasonFixtures is available and the cached
  // API rows hold finished matches without xG (detail=full omits xG while detail=nav carries it).
  const cachedUsable =
    Array.isArray(cached?.matches) &&
    (cached.source === "snapshot" ||
      !f.manifest?.capabilities?.navSeasonFixtures ||
      !cached.matches.some((row) => row?.status === "finished") ||
      cached.matches.some(
        (row) => finiteXg(row?.xg_home) != null || finiteXg(row?.home?.xg) != null,
      ));
  const rows = (
    cachedUsable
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
export async function recoverMatchNavUnpinned({ league, season: rawSeason }, { signal } = {}) {
  const season = normalizeFixtureSeason(rawSeason);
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
  if (!unknown || !named.length) return groups;
  const numericNamed = named.filter((g) => !g.playoff && /^\d+$/.test(g.name));
  const otherNamed = named.filter((g) => g.playoff || !/^\d+$/.test(g.name));
  if (!numericNamed.length) return groups;
  const size = Math.max(...numericNamed.map((group) => group.matches.length));
  const clubs = new Set(numericNamed.flatMap((group) => group.matches.flatMap(sides)));
  if (size < 2 || clubs.has(null) || clubs.size !== 2 * size) return groups;
  // Support mixed prefix stages (e.g. UEFA Qualifying before League Phase 1..5) while refusing
  // to infer across post-season playoffs or mid-season knockout stages.
  let minAllowedTime = -Infinity;
  if (otherNamed.length) {
    if (otherNamed.some((g) => g.playoff)) return groups;
    const minNumericTime = Math.min(
      ...numericNamed.flatMap((g) => g.matches.map(kickoff)),
    );
    const otherTimes = otherNamed.flatMap((g) => g.matches.map(kickoff));
    const maxOtherTime = Math.max(...otherTimes);
    if (!Number.isFinite(minNumericTime) || !Number.isFinite(maxOtherTime) || maxOtherTime >= minNumericTime) {
      return groups;
    }
    minAllowedTime = maxOtherTime;
  }
  const maxRounds = 2 * (clubs.size - 1);
  const eligible = [];
  const leftover = [];
  for (const match of unknown.matches) {
    const [h, a] = sides(match);
    const fitsClubPool = h != null && a != null && clubs.has(h) && clubs.has(a);
    const afterPrefix = !otherNamed.length || kickoff(match) > minAllowedTime;
    if (fitsClubPool && afterPrefix) eligible.push(match);
    else leftover.push(match);
  }
  let rest = eligible.sort(byKickoff);
  // Merge equivalent numeric labels ("02" and "2") under their canonical integer key so no named fixture is ever dropped.
  const byNumber = new Map();
  for (const group of numericNamed) {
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
        label: group.label || roundLabel(String(num)),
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
  const pairOf = (h, a) => (h < a ? `${h}|${a}` : `${a}|${h}`);
  const MAX_ROUND_SPAN_MS = 5 * 86_400_000;
  const fillGroup = (group, groupNum) => {
    if (group.matches.length >= size) return false;
    const seen = new Set(group.matches.flatMap(sides));
    const cutoff = laterCompleteTime(groupNum);
    let any = false;
    for (let added = true; added && group.matches.length < size;) {
      added = false;
      const next = new Map();
      const pairCounts = new Map();
      for (const match of rest) {
        const [mh, ma] = sides(match);
        if (mh && ma) {
          const pk = pairOf(mh, ma);
          pairCounts.set(pk, (pairCounts.get(pk) || 0) + 1);
        }
        for (const club of [mh, ma])
          if (!next.has(club)) next.set(club, match);
      }
      // Detect when the head of `rest` forms an intact disjoint full round within a 5-day matchday window
      // (e.g. J4 scheduled before a postponed J1 leg), while avoiding false positives when `rest[0]` is an
      // isolated postponed leg right before a strictly tighter full round at `rest[1..size]` (Astra #1, Fable #7).
      const fullRoundSpan = (slice) => {
        if (slice.length !== size) return Infinity;
        const s = new Set(slice.flatMap(sides));
        if (s.size !== clubs.size || ![...s].every((c) => clubs.has(c))) return Infinity;
        const span = kickoff(slice[slice.length - 1]) - kickoff(slice[0]);
        return Number.isFinite(span) ? span : Infinity;
      };
      const headChunk = rest.length >= size ? rest.slice(0, size) : [];
      const headSpan = fullRoundSpan(headChunk);
      const shiftedSpan = rest.length > size ? fullRoundSpan(rest.slice(1, size + 1)) : Infinity;
      const headIsTrueRound = headSpan <= MAX_ROUND_SPAN_MS && !(shiftedSpan < headSpan);
      const headFullSet = headIsTrueRound ? new Set(headChunk) : null;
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
        // GH #409 (Astra #5): never steal a reverse fixture from an intact later full round at the head of `rest`
        // when the other leg is also still unnamed later in `rest` (preserves R46 isolated postponed matches!).
        if (
          cutoff < Infinity &&
          kickoff(match) >= cutoff &&
          headFullSet?.has(match) &&
          (pairCounts.get(pairOf(home, away)) || 0) > 1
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
        if (group && group.matches.length < size && fillGroup(group, k)) {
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
    if (rest.length < size) {
      if (!rest.length) break;
      // Allow skipping an absent historical round `n` only when too few unnamed fixtures remain to build
      // round `n` AND a later partial named round `k > n` is chronologically plausible (at least 2 days / 48 h per
      // round step after the preceding named round, supporting compressed schedules while ruling out out-of-order
      // advance fixtures like round 5 on Aug 5 after round 1 on Aug 1) AND `rest[0]` is no earlier than round
      // `k`'s matchday window (preserving postponed counterparts played after round `k`).
      let prevNum = null;
      let prevTime = -Infinity;
      for (const [k, g] of byNumber) {
        if (k < n && Number.isFinite(g.firstTime) && (prevNum == null || k > prevNum)) {
          prevNum = k;
          prevTime = g.firstTime;
        }
      }
      const MIN_ROUND_GAP_MS = 2 * 86_400_000;
      const headTime = kickoff(rest[0]);
      let canSkipToLaterPartial = false;
      for (const [k, g] of byNumber) {
        if (
          k > n &&
          g.matches.length < size &&
          Number.isFinite(g.firstTime) &&
          (prevNum == null || g.firstTime - prevTime >= (k - prevNum) * MIN_ROUND_GAP_MS) &&
          headTime >= g.firstTime - MAX_ROUND_SPAN_MS
        ) {
          canSkipToLaterPartial = true;
          break;
        }
      }
      if (canSkipToLaterPartial) continue;
      break;
    }
    const chunk = rest.slice(0, size);
    const seen = new Set(chunk.flatMap(sides));
    if (seen.size !== clubs.size || [...seen].some((club) => !clubs.has(club)))
      break;
    const name = String(n);
    const hasLeagueStage = [...byNumber.values()].some((g) => /^Phase de ligue · /i.test(g.label || ""));
    byNumber.set(n, {
      key: `regular:${name}`,
      name,
      playoff: false,
      label: roundLabel(hasLeagueStage ? `League Stage - Round ${name}` : name),
      inferred: true,
      matches: chunk,
      firstTime: kickoff(chunk[0]),
    });
    rest = rest.slice(size);
    fillUpTo(n);
  }
  const numericOut = [...byNumber.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([, group]) => group);
  const out = [...otherNamed, ...numericOut];
  const remaining = [...rest, ...leftover].sort(byKickoff);
  return remaining.length ? [...out, { ...unknown, matches: remaining }] : out;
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
 * the dates (inferRounds); round-less competitions partitioned into weekly matchweeks; undated matches left out. */
export function navRounds(value) {
  if (!value?.matches?.length) return [];
  return withWeeklyMatchdays(
    inferRounds(
      matchdayGroups(withoutUnsetTimes(value.matches), value.rounds),
    ),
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
