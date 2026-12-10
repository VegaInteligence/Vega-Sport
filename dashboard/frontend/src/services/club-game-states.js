/**
 * What a club does with the score, read from each match's goal timeline: time spent
 * leading, reactions, leads lost, and the goals of each half. Kept in its own module so
 * it can be read without the page's components.
 */
const num = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

const pointsOf = (diff) => (diff > 0 ? 3 : diff === 0 ? 1 : 0);

const SHOOTOUT_PERIODS = new Set(["penalties", "Penalties"]);

const PERIOD_RANK = {
  first_half: 1,
  second_half: 2,
  other: 3,
};

/**
 * Goal timeline per match, kept only when it reproduces the final score and gives every goal
 * its minute: a goal without one is not minute 0, its match's chronology is unknown and the
 * match leaves every count. `minutes` (time leading, level, behind) is null without any match
 * kept. The halves keep the matches whose every goal has its half (`halfMatches`): a goal after
 * the 90th minute without the source's period may be stoppage or extra time.
 */
export function gameStates(rows, clubId) {
  const out = {
    matches: 0,
    halfMatches: 0,
    // Goals of each half over the same matches, and the points the half-time scores would give.
    halves: {
      first: { gf: 0, ga: 0 },
      second: { gf: 0, ga: 0 },
      halfTimePoints: 0,
      points: 0,
    },
    scoredFirst: { matches: 0, points: 0, w: 0, d: 0, l: 0 },
    concededFirst: { matches: 0, points: 0, w: 0, d: 0, l: 0 },
    goalless: 0,
    pointsFromBehind: 0,
    pointsDropped: 0,
    minutes: { lead: 0, level: 0, behind: 0 },
    comebacks: [],
    collapses: [],
  };
  for (const row of rows) {
    const rawGoals = (row.match.shots || [])
      .filter((s) => (s.isGoal || s.isOwnGoal) && !SHOOTOUT_PERIODS.has(s.period))
      .map((s) => {
        const rawMinute = num(s.minute);
        const added = Math.max(0, num(s.minuteAdded) || 0);
        const half =
          s.period === "first_half" || s.period === "second_half"
            ? s.period
            : s.period
              ? "other"
              : rawMinute == null || rawMinute > 90
                ? null
                : rawMinute <= 45
                  ? "first_half"
                  : "second_half";
        return {
          rawMinute,
          added,
          period: s.period || null,
          mine: s.isOwnGoal ? s.teamId !== clubId : s.teamId === clubId,
          half,
        };
      });
    const wentEt =
      row.match?.extraTime === true ||
      rawGoals.some((g) => g.period === "extra_time");
    const goals = rawGoals
      .map((g) => {
        const periodRank = g.half
          ? PERIOD_RANK[g.half]
          : wentEt && g.rawMinute != null && g.rawMinute > 90
            ? PERIOD_RANK.other
            : 2.5;
        let clock = null;
        if (g.rawMinute != null) {
          if (g.half === "first_half") {
            clock = Math.min(45, g.rawMinute);
          } else if (g.half === "second_half") {
            const m2 = g.rawMinute > 90 ? g.rawMinute : g.rawMinute + g.added;
            clock = wentEt ? Math.min(90, m2) : m2;
          } else if (g.half === "other") {
            clock =
              g.rawMinute >= 120
                ? g.rawMinute + g.added
                : Math.min(120, Math.max(90, g.rawMinute));
          } else {
            clock = g.rawMinute + g.added;
          }
        }
        return { ...g, periodRank, minute: clock };
      })
      .sort(
        (a, b) =>
          a.periodRank - b.periodRank ||
          (a.rawMinute ?? -1) - (b.rawMinute ?? -1) ||
          a.added - b.added,
      );
    if (
      goals.filter((g) => g.mine).length !== row.gf ||
      goals.filter((g) => !g.mine).length !== row.ga ||
      goals.some((g) => g.minute == null)
    )
      continue;
    out.matches++;
    if (goals.every((goal) => goal.half)) {
      out.halfMatches++;
      let pause = 0;
      for (const goal of goals) {
        const half = goal.half === "first_half" ? out.halves.first : goal.half === "second_half" ? out.halves.second : null;
        if (half) half[goal.mine ? "gf" : "ga"]++;
        if (goal.half === "first_half") pause += goal.mine ? 1 : -1;
      }
      out.halves.halfTimePoints += pointsOf(pause);
      out.halves.points += row.points;
    }
    let diff = 0,
      last = 0,
      led = false,
      trailed = false;
    const end = Math.max(wentEt ? 120 : 93, ...goals.map((g) => g.minute + 1));
    for (const goal of goals) {
      const span = Math.max(0, goal.minute - last);
      out.minutes[diff > 0 ? "lead" : diff < 0 ? "behind" : "level"] += span;
      last = Math.max(last, goal.minute);
      diff += goal.mine ? 1 : -1;
      if (diff > 0) led = true;
      if (diff < 0) trailed = true;
    }
    out.minutes[diff > 0 ? "lead" : diff < 0 ? "behind" : "level"] +=
      Math.max(0, end - last);
    if (!goals.length) out.goalless++;
    else {
      const bucket = goals[0].mine ? out.scoredFirst : out.concededFirst;
      bucket.matches++;
      bucket.points += row.points;
      bucket[row.result === "V" ? "w" : row.result === "N" ? "d" : "l"]++;
    }
    if (trailed && row.points) {
      out.pointsFromBehind += row.points;
      out.comebacks.push(row);
    }
    if (led && row.points < 3) {
      out.pointsDropped += 3 - row.points;
      out.collapses.push(row);
    }
  }
  if (!out.matches) out.minutes = null;
  return out;
}
