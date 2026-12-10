/**
 * Pure European club pool aggregation & reconstruction shared between the Read API
 * (GET /api/clubs/europe/summary) and the dashboard frontend (services/club-scout.js).
 *
 * Keeps exact metric, expected-points (Poisson xG), coverage, paired-support, position,
 * centile, phase and Vega-index parity with club-scout.js while replacing 10 raw
 * /api/clubs/europe/matches downloads (~2.3 MB) with one compact summary payload.
 */

export const EUROPE_STATS = {
  xg: "expected_goals",
  npxg: "expected_goals_non_penalty",
  xgOpen: "expected_goals_open_play",
  xgSet: "expected_goals_set_play",
  xgot: "expected_goals_on_target",
  shots: "total_shots",
  sot: "ShotsOnTarget",
  shotsIn: "shots_inside_box",
  shotsOut: "shots_outside_box",
  bigChances: "big_chance",
  bigMissed: "big_chance_missed_title",
  possession: "BallPossesion",
  passes: "passes",
  passesAccurate: "accurate_passes",
  oppHalfPasses: "opposition_half_passes",
  ownHalfPasses: "own_half_passes",
  longBalls: "long_balls_accurate",
  crosses: "accurate_crosses",
  touchesBox: "touches_opp_box",
  dribbles: "dribbles_succeeded",
  duels: "duel_won",
  groundDuels: "ground_duels_won",
  aerials: "aerials_won",
  tackles: "matchstats.headers.tackles",
  interceptions: "interceptions",
  clearances: "clearances",
  blocks: "shot_blocks",
  fouls: "fouls",
  yellow: "yellow_cards",
  red: "red_cards",
  corners: "corners",
  offsides: "Offsides",
  saves: "keeper_saves",
  distance: "physical_metrics_distance_covered",
  running: "physical_metrics_running",
  sprinting: "physical_metrics_sprinting",
  walking: "physical_metrics_walking",
  sprints: "physical_metrics_number_of_sprints",
};

const finite = (v) => typeof v === "number" && Number.isFinite(v);
const num = (v) => (finite(v) ? v : null);
const count = (v) => (Number.isInteger(v) && v >= 0 ? v : null);
const known = (...values) => values.every(finite);

const MAX_XG = 100;

function poisson(lambda) {
  const n = Math.ceil(lambda + 12 * Math.sqrt(lambda) + 12);
  const out = new Array(n + 1);
  let p = Math.exp(-lambda);
  for (let k = 0; k <= n; k++) {
    out[k] = p;
    p = (p * lambda) / (k + 1);
  }
  return out;
}

function winMass(p, q) {
  let total = 0;
  let below = 0;
  for (let i = 0; i < p.length; i++) {
    total += p[i] * below;
    if (i < q.length) below += q[i];
  }
  return total;
}

export function outcomeChances(xgFor, xgAgainst) {
  if (
    !finite(xgFor) ||
    !finite(xgAgainst) ||
    xgFor < 0 ||
    xgAgainst < 0 ||
    xgFor > MAX_XG ||
    xgAgainst > MAX_XG
  )
    return null;
  const a = poisson(Math.max(0.01, xgFor));
  const b = poisson(Math.max(0.01, xgAgainst));
  const win = winMass(a, b);
  const loss = winMass(b, a);
  let draw = 0;
  for (let k = 0; k < Math.min(a.length, b.length); k++) draw += a[k] * b[k];
  const total = win + draw + loss;
  if (!(total > 0) || !Number.isFinite(total)) return null;
  return {
    win: win / total,
    draw: draw / total,
    loss: loss / total,
    xpts: (3 * win + draw) / total,
  };
}

function scoringOf(row) {
  const ownGoalsFor = count(row.match?.[row.side]?.ownGoalsFor);
  const ownGoalsAgainst = count(row.opponent?.ownGoalsFor);
  return ownGoalsFor === null || ownGoalsAgainst === null
    ? null
    : { ownGoalsFor, ownGoalsAgainst };
}

function penaltiesOf(row) {
  return count(row.match?.[row.side]?.penaltyAttempts);
}

const meanOf = (value) => ({
  get: (rows) => {
    let total = 0;
    let n = 0;
    for (const row of rows) {
      const v = value(row);
      if (finite(v)) {
        total += v;
        n++;
      }
    }
    return n ? total / n : null;
  },
  count: (rows) => rows.filter((row) => finite(value(row))).length,
});

const ratioOf = (pair, scale = 100) => {
  const supported = (row) => {
    const p = pair(row);
    return p && finite(p[0]) && finite(p[1]) ? p : null;
  };
  return {
    get: (rows) => {
      let a = 0;
      let b = 0;
      for (const row of rows) {
        const p = supported(row);
        if (!p) continue;
        a += p[0];
        b += p[1];
      }
      return b > 0 ? (scale * a) / b : null;
    },
    count: (rows) => rows.filter(supported).length,
  };
};

const totalOf = (value) => ({
  get: (rows) => {
    const values = rows.map(value).filter(finite);
    return values.length ? values.reduce((a, b) => a + b, 0) : null;
  },
  count: (rows) => rows.filter((row) => finite(value(row))).length,
});

const own = (key) => (row) => row.own?.[key];
const opp = (key) => (row) => row.opp?.[key];
const share = (key) =>
  ratioOf((x) =>
    known(x.own?.[key], x.opp?.[key]) ? [x.own[key], x.own[key] + x.opp[key]] : null,
  );

export const POOL_METRICS = {
  ppm: { better: 1, ...meanOf((x) => x.points) },
  xpts: { better: 1, ...meanOf((x) => x.xpts) },
  goalsFor: { better: 1, ...meanOf((x) => x.gf) },
  goalsAgainst: { better: -1, ...meanOf((x) => x.ga) },
  xg: { better: 1, ...meanOf(own("xg")) },
  npxg: { better: 1, ...meanOf(own("npxg")) },
  xgOpen: { better: 1, ...meanOf(own("xgOpen")) },
  bigChances: { better: 1, ...meanOf(own("bigChances")) },
  shots: { better: 1, ...meanOf(own("shots")) },
  shotsOnTarget: { better: 1, ...meanOf(own("sot")) },
  xgPerShot: {
    better: 1,
    ...ratioOf((x) => {
      const penalties = penaltiesOf(x);
      return penalties === null || !known(x.own?.npxg, x.own?.shots)
        ? null
        : [x.own.npxg, x.own.shots - penalties];
    }, 1),
  },
  boxShots: { better: 1, ...ratioOf((x) => [x.own?.shotsIn, x.own?.shots]) },
  touchesBox: { better: 1, ...meanOf(own("touchesBox")) },
  finishing: {
    better: 1,
    ...meanOf((x) => {
      const scoring = scoringOf(x);
      return scoring && finite(x.own?.xg) ? x.gf - scoring.ownGoalsFor - x.own.xg : null;
    }),
  },
  keeper: {
    better: 1,
    ...meanOf((x) => {
      const scoring = scoringOf(x);
      return scoring && finite(x.opp?.xgot) ? x.opp.xgot - (x.ga - scoring.ownGoalsAgainst) : null;
    }),
  },
  conversion: {
    better: 1,
    ...ratioOf((x) => {
      const scoring = scoringOf(x);
      return scoring ? [x.gf - scoring.ownGoalsFor, x.own?.shots] : null;
    }),
  },
  xga: { better: -1, ...meanOf(opp("xg")) },
  npxga: { better: -1, ...meanOf(opp("npxg")) },
  shotsAgainst: { better: -1, ...meanOf(opp("shots")) },
  bigChancesAgainst: { better: -1, ...meanOf(opp("bigChances")) },
  touchesBoxAgainst: { better: -1, ...meanOf(opp("touchesBox")) },
  shotsOnTargetAgainst: { better: -1, ...meanOf(opp("sot")) },
  xgOpenAgainst: { better: -1, ...meanOf(opp("xgOpen")) },
  passesAgainst: { better: 0, ...meanOf(opp("passes")) },
  xgot: { better: 1, ...meanOf(own("xgot")) },
  placement: {
    better: 1,
    ...meanOf((x) => (known(x.own?.xgot, x.own?.xg) ? x.own.xgot - x.own.xg : null)),
  },
  cleanSheets: {
    better: 1,
    ...ratioOf((x) => (finite(x.ga) ? [x.ga === 0 ? 1 : 0, 1] : null)),
  },
  possession: { better: 0, ...meanOf(own("possession")) },
  passes: { better: 0, ...meanOf(own("passes")) },
  passAccuracy: { better: 1, ...ratioOf((x) => [x.own?.passesAccurate, x.own?.passes]) },
  fieldTilt: { better: 1, ...share("oppHalfPasses") },
  boxShare: { better: 1, ...share("touchesBox") },
  directness: { better: 0, ...ratioOf((x) => [x.own?.longBalls, x.own?.passesAccurate]) },
  crosses: { better: 0, ...meanOf(own("crosses")) },
  ppda: {
    better: -1,
    ...ratioOf(
      (x) =>
        known(x.opp?.ownHalfPasses, x.own?.tackles, x.own?.interceptions, x.own?.fouls)
          ? [x.opp.ownHalfPasses, x.own.tackles + x.own.interceptions + x.own.fouls]
          : null,
      1,
    ),
  },
  defActions: {
    better: 0,
    ...meanOf((x) =>
      known(x.own?.tackles, x.own?.interceptions, x.own?.possession) && x.own.possession < 100
        ? ((x.own.tackles + x.own.interceptions) * 50) / (100 - x.own.possession)
        : null,
    ),
  },
  duels: { better: 1, ...share("duels") },
  aerials: { better: 1, ...share("aerials") },
  fouls: { better: 0, ...meanOf(own("fouls")) },
  xgSet: { better: 1, ...meanOf(own("xgSet")) },
  xgSetAgainst: { better: -1, ...meanOf(opp("xgSet")) },
  setShare: { better: 0, ...ratioOf((x) => [x.own?.xgSet, x.own?.xg]) },
  corners: { better: 1, ...meanOf(own("corners")) },
  cornersAgainst: { better: -1, ...meanOf(opp("corners")) },
  yellow: { better: -1, ...meanOf(own("yellow")) },
  red: { better: -1, ...totalOf(own("red")) },
  distance: { better: 0, ...meanOf((x) => (finite(x.own?.distance) ? x.own.distance / 1000 : null)) },
  running: { better: 0, ...meanOf((x) => (finite(x.own?.running) ? x.own.running / 1000 : null)) },
  sprinting: { better: 0, ...meanOf(own("sprinting")) },
  walking: { better: 0, ...meanOf((x) => (finite(x.own?.walking) ? x.own.walking / 1000 : null)) },
  sprints: { better: 0, ...meanOf(own("sprints")) },
};

const SHOT_METRICS = ["xgPerShot", "finishing", "keeper", "conversion"];
const PHYSICAL_METRICS = ["distance", "running", "sprinting", "walking", "sprints"];
const MIN_MEASURED = 5;
const POOL_PHASES = [
  { key: "attack", keys: ["xg", "bigChances", "touchesBox", "xgPerShot"] },
  { key: "defence", keys: ["xga", "bigChancesAgainst", "touchesBoxAgainst", "shotsAgainst"] },
  { key: "control", keys: ["fieldTilt", "boxShare", "passAccuracy"] },
  { key: "pressing", keys: ["ppda", "duels", "aerials"] },
  { key: "setpieces", keys: ["xgSet", "xgSetAgainst", "corners"] },
  { key: "finishing", keys: ["finishing", "keeper"] },
];

function centile(values, value, better = 1) {
  if (value == null || values.length < 5) return null;
  let below = 0;
  let equal = 0;
  for (const v of values)
    if (v < value) below++;
    else if (v === value) equal++;
  const raw = Math.round((100 * (below + equal / 2)) / values.length);
  return better === -1 ? 100 - raw : raw;
}

function median(values) {
  if (!values.length) return null;
  const s = [...values].sort((a, b) => a - b);
  const m = Math.floor(s.length / 2);
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

function quantile(sorted, q) {
  if (!sorted.length) return null;
  const pos = (sorted.length - 1) * q;
  const lo = Math.floor(pos);
  const hi = Math.ceil(pos);
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo);
}

function teamRows(matches, clubId, leagueId) {
  return matches
    .filter(
      (m) =>
        m.status === "finished" &&
        (m.home?.id === clubId || m.away?.id === clubId) &&
        (!leagueId ||
          (leagueId instanceof Set ? leagueId.has(m.leagueId) : m.leagueId === leagueId)) &&
        Number.isInteger(m.home.score) &&
        Number.isInteger(m.away.score),
    )
    .sort((a, b) => String(a.timeUtc || a.date).localeCompare(String(b.timeUtc || b.date)))
    .map((m) => {
      const side = m.home.id === clubId ? "home" : "away";
      const other = side === "home" ? "away" : "home";
      const reliable = m.coverage?.teamStatsReliable !== false && m.stats?.length;
      const statMap = reliable ? new Map(m.stats.map((stat) => [stat.key, stat])) : null;
      const read = (s) =>
        Object.fromEntries(
          Object.entries(EUROPE_STATS).map(([name, key]) => {
            const row = statMap?.get(key);
            return [name, row ? num(row[s]) : null];
          }),
        );
      const gf = m[side].score;
      const ga = m[other].score;
      const ownStats = reliable ? read(side) : null;
      const oppStats = reliable ? read(other) : null;
      return {
        match: m,
        side,
        opponent: m[other],
        gf,
        ga,
        result: gf > ga ? "V" : gf === ga ? "N" : "D",
        points: gf > ga ? 3 : gf === ga ? 1 : 0,
        own: ownStats,
        opp: oppStats,
        xpts:
          ownStats?.xg != null && oppStats?.xg != null
            ? (outcomeChances(ownStats.xg, oppStats.xg)?.xpts ?? null)
            : null,
      };
    });
}

function pairedFields(rows) {
  const points = rows.filter((row) => finite(row.xpts));
  const xg = rows.filter((row) => finite(row.own?.xg) && finite(row.opp?.xg));
  const actual = points.reduce((t, row) => t + row.points, 0);
  const expected = points.reduce((t, row) => t + row.xpts, 0);
  const xgFor = xg.reduce((t, row) => t + row.own.xg, 0);
  const xgAgainst = xg.reduce((t, row) => t + row.opp.xg, 0);
  const delta = xg.reduce((t, row) => t + (row.own.xg - row.opp.xg), 0);
  return {
    pairedMatches: points.length,
    pairedActualPoints: points.length ? actual : null,
    pairedExpectedPoints: points.length ? expected : null,
    pairedPointsDelta: points.length ? actual - expected : null,
    pairedXgMatches: xg.length,
    pairedXgFor: xg.length ? xgFor : null,
    pairedXgAgainst: xg.length ? xgAgainst : null,
    pairedXgDelta: xg.length ? delta : null,
    pairedXgDeltaPerMatch: xg.length ? delta / xg.length : null,
  };
}

function recordOf(rows) {
  const r = { matches: rows.length, w: 0, d: 0, l: 0, gf: 0, ga: 0, points: 0 };
  for (const row of rows) {
    r[row.result === "V" ? "w" : row.result === "N" ? "d" : "l"]++;
    r.gf += row.gf;
    r.ga += row.ga;
    r.points += row.points;
  }
  return r;
}

function valuesOf(rows) {
  return Object.fromEntries(
    Object.entries(POOL_METRICS).map(([key, metric]) => [key, metric.get(rows)]),
  );
}

function coverageOf(rows) {
  return Object.fromEntries(
    Object.entries(POOL_METRICS).map(([key, metric]) => [key, metric.count(rows)]),
  );
}

function rankCohort(clubs, { perMatch = false } = {}) {
  const per = (club, value) => (perMatch ? value / (club.record.matches || 1) : value);
  clubs.sort(
    (a, b) =>
      per(b, b.record.points) - per(a, a.record.points) ||
      per(b, b.record.gf - b.record.ga) - per(a, a.record.gf - a.record.ga) ||
      per(b, b.record.gf) - per(a, a.record.gf) ||
      a.name.localeCompare(b.name, "fr"),
  );
  clubs.forEach((club, i) => (club.position = i + 1));
  const covered = !perMatch && clubs.every((club) => club.pairedMatches === club.record.matches);
  const xptsKey = (club) =>
    club.pairedMatches > 0
      ? covered
        ? club.pairedExpectedPoints
        : club.pairedExpectedPoints / club.pairedMatches
      : null;
  [...clubs]
    .sort((a, b) => {
      const x = xptsKey(a);
      const y = xptsKey(b);
      return x === null || y === null ? (x === null) - (y === null) : y - x;
    })
    .forEach((club, i) => (club.xptsPosition = i + 1));
  const distributions = Object.fromEntries(
    Object.keys(POOL_METRICS).map((key) => [
      key,
      clubs.map((club) => club.values[key]).filter((v) => v != null),
    ]),
  );
  const scarce = (key) =>
    (SHOT_METRICS.includes(key) || PHYSICAL_METRICS.includes(key)) && distributions[key].length < MIN_MEASURED;
  for (const club of clubs) {
    club.centiles = Object.fromEntries(
      Object.entries(POOL_METRICS).map(([key, metric]) => [
        key,
        centile(distributions[key], club.values[key], metric.better || 1),
      ]),
    );
    club.ranks = Object.fromEntries(
      Object.entries(POOL_METRICS).map(([key, metric]) => {
        const v = club.values[key];
        if (v == null || scarce(key)) return [key, null];
        const better = metric.better === -1 ? (x) => x < v : (x) => x > v;
        return [key, 1 + distributions[key].filter(better).length];
      }),
    );
    club.phases = Object.fromEntries(
      POOL_PHASES.map((phase) => {
        const vals = phase.keys.map((k) => club.centiles[k]).filter((v) => v != null);
        return [
          phase.key,
          vals.length ? Math.round(vals.reduce((a, b) => a + b, 0) / vals.length) : null,
        ];
      }),
    );
    const weights = {
      attack: 0.3,
      defence: 0.3,
      control: 0.15,
      pressing: 0.1,
      setpieces: 0.05,
      finishing: 0.1,
    };
    let total = 0;
    let weight = 0;
    for (const [k, w] of Object.entries(weights))
      if (club.phases[k] != null) {
        total += club.phases[k] * w;
        weight += w;
      }
    club.vegaIndex = weight ? Math.round(total / weight) : null;
  }
  const stats = Object.fromEntries(
    Object.keys(POOL_METRICS).map((key) => {
      const sorted = scarce(key) ? [] : [...distributions[key]].sort((a, b) => a - b);
      return [
        key,
        {
          median: median(sorted),
          dist: [0.1, 0.25, 0.5, 0.75, 0.9].map((q) => quantile(sorted, q)),
          min: sorted[0],
          max: sorted[sorted.length - 1],
        },
      ];
    }),
  );
  [...clubs]
    .sort((a, b) => (b.vegaIndex ?? -1) - (a.vegaIndex ?? -1))
    .forEach((club, i) => (club.vegaRank = i + 1));
  return { clubs, stats };
}

function summarizeRows(rows, { includeMetrics = true } = {}) {
  const rec = recordOf(rows);
  const xptsTotal = rows.filter((x) => finite(x.xpts)).reduce((t, x) => t + x.xpts, 0);
  const paired = pairedFields(rows);
  return {
    played: rec.matches,
    w: rec.w,
    d: rec.d,
    l: rec.l,
    gf: rec.gf,
    ga: rec.ga,
    points: rec.points,
    cleanSheetsCount: rows.filter((row) => row.ga === 0).length,
    xptsTotal,
    ...paired,
    ...(includeMetrics
      ? {
          values: valuesOf(rows),
          coverage: coverageOf(rows),
          matchIds: rows.map((row) => row.match.id),
        }
      : {}),
  };
}

/**
 * Server-side aggregator for GET /api/clubs/europe/summary: turns the Top 7 + UEFA finished
 * collected matches into compact per-club domestic & European summaries with exact parity.
 */
export function summarizeEuropeMatches({
  season,
  generation = null,
  builtAt = null,
  level = { kind: "elo", label: "Elo du classement de puissance", scope: "clubs" },
  leagues = [],
  uefa = [],
  clubs = [],
  levels = {},
  matches = [],
}) {
  const byClub = new Map();
  for (const m of matches) {
    for (const id of [m.home?.id, m.away?.id]) {
      if (!id) continue;
      let list = byClub.get(id);
      if (!list) {
        list = [];
        byClub.set(id, list);
      }
      list.push(m);
    }
  }
  const uefaIds = uefa.map((c) => c.id);
  const summarizedClubs = clubs.map((club) => {
    const clubMatches = byClub.get(club.id) || [];
    const domRows = teamRows(clubMatches, club.id, club.leagueId);
    const eurScope = new Set([club.leagueId, ...uefaIds]);
    const eurRows = teamRows(clubMatches, club.id, eurScope);
    return {
      ...club,
      domestic: summarizeRows(domRows, { includeMetrics: false }),
      european: summarizeRows(eurRows, { includeMetrics: true }),
    };
  });
  return {
    season,
    ...(generation != null ? { generation } : {}),
    builtAt,
    level,
    leagues,
    uefa,
    clubs: summarizedClubs,
    levels,
  };
}

function cohortMember(member, league, agg) {
  return {
    id: member.id,
    name: member.name,
    imageUrl: member.imageUrl,
    country: member.country,
    league,
    rows: [],
    matchIds: agg.matchIds || [],
    cleanSheetsCount: agg.cleanSheetsCount ?? 0,
    record: {
      matches: agg.played,
      w: agg.w,
      d: agg.d,
      l: agg.l,
      gf: agg.gf,
      ga: agg.ga,
      points: agg.points,
    },
    xptsTotal: agg.xptsTotal,
    pairedMatches: agg.pairedMatches,
    pairedActualPoints: agg.pairedActualPoints,
    pairedExpectedPoints: agg.pairedExpectedPoints,
    pairedPointsDelta: agg.pairedPointsDelta,
    pairedXgMatches: agg.pairedXgMatches,
    pairedXgFor: agg.pairedXgFor,
    pairedXgAgainst: agg.pairedXgAgainst,
    pairedXgDelta: agg.pairedXgDelta,
    pairedXgDeltaPerMatch: agg.pairedXgDeltaPerMatch,
    values: { ...(agg.values || {}) },
    coverage: { ...(agg.coverage || {}) },
  };
}

/**
 * Client-side pool builder from GET /api/clubs/europe/summary: produces the exact shape of
 * buildEuropePool(data) (strength map, leaguePosition, leagueXptsPosition, club cohorts, levels).
 */
export function buildEuropePoolFromSummary(summary) {
  const strength = new Map();
  const clubs = [];
  for (const league of summary.leagues || []) {
    const members = (summary.clubs || []).filter((c) => c.leagueId === league.id);
    const domCohort = rankCohort(
      members
        .filter((m) => (m.domestic?.played || 0) > 0)
        .map((m) => cohortMember(m, league, m.domestic)),
    );
    const memberById = new Map(members.map((m) => [m.id, m]));
    for (const club of domCohort.clubs) {
      const member = memberById.get(club.id);
      strength.set(club.id, {
        score: member?.level ?? null,
        coefficient: member?.uefaCoefficient ?? null,
        position: club.position,
        xptsPosition: club.xptsPosition,
        league,
      });
    }
    const eurCohort = rankCohort(
      members
        .filter((m) => (m.european?.played || 0) > 0)
        .map((m) => cohortMember(m, league, m.european)),
    );
    for (const club of eurCohort.clubs) {
      const s = strength.get(club.id);
      club.strength = s?.score ?? null;
      club.leaguePosition = s?.position ?? null;
      club.leagueXptsPosition = s?.xptsPosition ?? null;
      club.coefficient = s?.coefficient ?? null;
    }
    clubs.push(...eurCohort.clubs);
  }
  return {
    season: summary.season,
    builtAt: summary.builtAt,
    clubs,
    strength,
    levels: new Map(Object.entries(summary.levels || {})),
  };
}
