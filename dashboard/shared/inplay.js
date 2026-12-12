/**
 * Win, draw and loss during a match: the forecast carried through its minutes. The same
 * calculation as backend/vega/inplay.py (which fits the model and documents it); the two
 * are held together by the values both test suites check. Shared by the read API
 * (/api/forecasts/live, from the base's events) and the site (from the live feed's, while
 * the base has not read the match yet).
 */
export const MAX_GOALS = 10;
export const QUARTERS = 6;
export const ADDED = 8;
export const MAX_RED = 2;
export const STATE_FROM = 60; // inplay.STATE_FROM: the minute from which the score changes the rates
export const ELO_HOME = 60; // power.ELO_HOME: the home side's advantage, 0 on neutral ground
// inplay.EXTRA_SHARE: extra time's share of a match's goals, scored at the match's mean rate per minute (an
// assumption: the base has no fitted extra-time share yet).
export const EXTRA_SHARE = 1 / 3;

/** P(0..top) of a Poisson law, the last cell taking the tail. */
export function poisson(lam, top = MAX_GOALS) {
  const out = [];
  let p = Math.exp(-lam);
  for (let k = 0; k < top; k++) {
    out.push(p);
    p *= lam / (k + 1);
  }
  out.push(Math.max(0, 1 - out.reduce((a, b) => a + b, 0)));
  return out;
}

/** Dixon and Coles' correction of the four lowest scores. */
export function tau(i, j, lh, la, rho) {
  if (i === 0 && j === 0) return 1 - lh * la * rho;
  if (i === 0 && j === 1) return 1 + lh * rho;
  if (i === 1 && j === 0) return 1 + la * rho;
  if (i === 1 && j === 1) return 1 - rho;
  return 1;
}

/**
 * A match's grid of scores (FAILURE_MODES § 81.1): rows the home side's goals 0 to `top`, columns the away side's, the
 * last row and column `top` goals or more; Dixon and Coles' law with the model's rho, cells below zero at zero, the grid
 * normalised. As vega/forecast.py score_grid, cut at `top`.
 */
export function scoreGrid(lh, la, rho = 0, top = 5) {
  const ph = poisson(lh, top), pa = poisson(la, top);
  const grid = ph.map((x, i) => pa.map((y, j) => Math.max(0, x * y * tau(i, j, lh, la, rho))));
  const total = grid.flat().reduce((a, b) => a + b, 0);
  return total > 0 ? grid.map((row) => row.map((v) => v / total)) : grid;
}

/** The expected goals of each side from the two strengths and the forecast's coefficients.
 * On neutral ground both sides share the symmetric mean intercept and slope. */
export function rates(model, eloHome, eloAway, neutral = false) {
  const d = (eloHome + (neutral ? 0 : ELO_HOME) - eloAway) / 400;
  if (neutral) {
    const base = 0.5 * (model.home_base + model.away_base);
    const slope = 0.5 * (model.home_slope + model.away_slope);
    return [Math.exp(base + slope * d), Math.exp(base - slope * d)];
  }
  return [Math.exp(model.home_base + model.home_slope * d), Math.exp(model.away_base - model.away_slope * d)];
}

/** The share of a match's goals still to come after `minute` (+ `added` minutes). */
export function remaining(profile, minute, added = 0) {
  const tail = profile[QUARTERS];
  if (minute >= 90) {
    const over = (added || 0) + Math.max(0, minute - 90);
    return tail * Math.max(0, 1 - Math.min(over, ADDED) / ADDED);
  }
  const clock = Math.max(0, minute);
  const index = Math.min(QUARTERS - 1, Math.floor(clock / 15));
  let rest = profile[index] * (1 - (clock - 15 * index) / 15) + tail;
  for (let k = index + 1; k < QUARTERS; k++) rest += profile[k];
  return rest;
}

/** In extra time, the share of a match's goals still to come after `minute` (90..120). */
export const extraRemaining = (minute) => EXTRA_SHARE * (120 - Math.min(120, Math.max(90, minute))) / 30;

/** (home win, draw, away win) from the present state. */
/** The share of a match's goals still to come after STATE_FROM (the present minute once past it). */
export const lateShare = (profile, minute, added = 0) => (minute >= STATE_FROM ? remaining(profile, minute, added) : remaining(profile, STATE_FROM, 0));

/** `late`: lateShare(...), the part of `share` the score changes the rates of (all of it when not given). */
export function outcome(rateHome, rateAway, share, scoreHome, scoreAway, redsHome, redsAway, model, rho = 0, late = null) {
  const home = Math.min(redsHome || 0, MAX_RED), away = Math.min(redsAway || 0, MAX_RED);
  // A side ahead and a side behind score `ahead` and `behind` times their rate (version 2); a level score changes neither.
  const lead = scoreHome === scoreAway ? [1, 1] : scoreHome > scoreAway ? [model.ahead ?? 1, model.behind ?? 1] : [model.behind ?? 1, model.ahead ?? 1];
  const tilted = late === null ? share : Math.min(late, share);
  const lh = rateHome * model.down ** home * model.up ** away * (share - tilted + tilted * lead[0]);
  const la = rateAway * model.down ** away * model.up ** home * (share - tilted + tilted * lead[1]);
  if (lh <= 0 && la <= 0) return scoreHome > scoreAway ? [1, 0, 0] : scoreHome === scoreAway ? [0, 1, 0] : [0, 0, 1];
  const ph = poisson(lh), pa = poisson(la);
  let win = 0, draw = 0, loss = 0;
  for (let i = 0; i < ph.length; i++)
    for (let j = 0; j < pa.length; j++) {
      const weight = ph[i] * pa[j] * Math.max(0, tau(scoreHome + i, scoreAway + j, rateHome, rateAway, rho));
      const final = scoreHome + i - scoreAway - j;
      if (final > 0) win += weight;
      else if (final === 0) draw += weight;
      else loss += weight;
    }
  const total = win + draw + loss;
  return total > 0 ? [win / total, draw / total, loss / total] : [1 / 3, 1 / 3, 1 / 3];
}

/**
 * The three probabilities at each minute from 0 to `last`. `events`: [{minute, added, kind,
 * side}] with kind "goal" or "red"; an event of minute m counts from minute m on (an event
 * past `last` at `last`). `extra`: the match went to extra time (the caller knows it: the
 * base's extra-time or shoot-out score, the live feed's period), `last` then up to 120. Its
 * minutes 0..90 are the same; after the 90th the three are a win in extra time, level at the
 * 120th (a shoot-out, outside the model) and a loss in extra time, the goals still to come
 * all "late" and without the low-score correction.
 */
export const STOPPAGE_MIX = [[2, 0.15], [4, 0.35], [6, 0.35], [8, 0.15]];
export const CTMC_MAX_DIFF = 8;
export const CTMC_SUBSTEPS = 2;

const EXPECTED_STOPPAGE = STOPPAGE_MIX.reduce((s, [m, w]) => s + m * w, 0);

function minuteShare(profile, minute) {
  if (minute < 90) {
    const idx = Math.min(QUARTERS - 1, Math.max(0, Math.floor(minute / 15)));
    return profile[idx] / 15;
  }
  return profile[QUARTERS] / EXPECTED_STOPPAGE;
}

function ctmcPropagate(rateHome, rateAway, startMin, endMin, scoreDiff, redsHome, redsAway, model) {
  const dMax = CTMC_MAX_DIFF;
  const size = 2 * dMax + 1;
  let p = new Array(size).fill(0);
  const clamped = Math.max(-dMax, Math.min(dMax, Math.trunc(scoreDiff)));
  p[clamped + dMax] = 1;
  const homeReds = Math.min(redsHome || 0, MAX_RED);
  const awayReds = Math.min(redsAway || 0, MAX_RED);
  const fh = model.down ** homeReds * model.up ** awayReds;
  const fa = model.down ** awayReds * model.up ** homeReds;
  const ahead = Number(model.ahead ?? 1);
  const behind = Number(model.behind ?? 1);
  const { profile } = model;
  for (let m = Math.trunc(startMin); m < Math.trunc(endMin); m++) {
    const ds = minuteShare(profile, m);
    if (ds <= 0) continue;
    const dtShare = ds / CTMC_SUBSTEPS;
    const late = m >= STATE_FROM;
    for (let s = 0; s < CTMC_SUBSTEPS; s++) {
      const nxt = new Array(size).fill(0);
      for (let idx = 0; idx < size; idx++) {
        const mass = p[idx];
        if (mass === 0) continue;
        const d = idx - dMax;
        let sh = 1, sa = 1;
        if (late && d > 0) { sh = ahead; sa = behind; }
        else if (late && d < 0) { sh = behind; sa = ahead; }
        const ph = Math.min(0.45, Math.max(0, rateHome * fh * sh * dtShare));
        const pa = Math.min(0.45, Math.max(0, rateAway * fa * sa * dtShare));
        const stay = Math.max(0, 1 - ph - pa);
        nxt[idx] += mass * stay;
        nxt[Math.min(size - 1, idx + 1)] += mass * ph;
        nxt[Math.max(0, idx - 1)] += mass * pa;
      }
      p = nxt;
    }
  }
  let win = 0, loss = 0;
  for (let idx = dMax + 1; idx < size; idx++) win += p[idx];
  const draw = p[dMax];
  for (let idx = 0; idx < dMax; idx++) loss += p[idx];
  const total = win + draw + loss;
  return total > 0 ? [win / total, draw / total, loss / total] : [1 / 3, 1 / 3, 1 / 3];
}

/** 1-minute CTMC In-Play v3 probabilities matching backend/vega/inplay.py ctmc_outcome (< 1e-9 parity). */
export function ctmcOutcome(rateHome, rateAway, minute, scoreHome, scoreAway, redsHome, redsAway, model, added = 0) {
  const diff = Math.trunc(scoreHome) - Math.trunc(scoreAway);
  const mNow = Math.max(0, Math.trunc(minute));
  const addNow = Math.max(0, Math.trunc(added || 0));
  if (mNow >= 90) {
    const remainingMix = STOPPAGE_MIX.filter(([stop]) => stop > addNow);
    if (!remainingMix.length) return diff > 0 ? [1, 0, 0] : diff === 0 ? [0, 1, 0] : [0, 0, 1];
    const wTot = remainingMix.reduce((s, [, w]) => s + w, 0);
    let hw = 0, dw = 0, aw = 0;
    for (const [stop, w] of remainingMix) {
      const [h, d, a] = ctmcPropagate(rateHome, rateAway, 90 + addNow, 90 + stop, diff, redsHome, redsAway, model);
      hw += (w / wTot) * h; dw += (w / wTot) * d; aw += (w / wTot) * a;
    }
    return [hw, dw, aw];
  }
  let hw = 0, dw = 0, aw = 0;
  for (const [stop, w] of STOPPAGE_MIX) {
    const [h, d, a] = ctmcPropagate(rateHome, rateAway, mNow, 90 + stop, diff, redsHome, redsAway, model);
    hw += w * h; dw += w * d; aw += w * a;
  }
  return [hw, dw, aw];
}

/** Regulation stoppage can arrive as either minute 93 or minute 90 plus 3. */
export function regulationMinute(minute, added = 0) {
  return minute === 90 && added > 0 ? 90 + added : minute;
}

/** One calculation for the chart and the ticker. No forecast once the live clock runs out of model time. */
export function minuteOutcome(rateHome, rateAway, minute, state, model, rho, extra, live) {
  if (extra && (minute > 90 || (live && minute === 90))) {
    const share = extraRemaining(minute);
    return outcome(rateHome, rateAway, share, ...state, model, 0, share);
  }
  if (live && minute >= 90 + ADDED) return null;
  if (model.version === "inplay-v3") {
    const added = minute < 90 ? 0 : live ? minute - 90 : ADDED;
    return ctmcOutcome(rateHome, rateAway, Math.min(90, minute), ...state, model, added);
  }
  return outcome(rateHome, rateAway, remaining(model.profile, minute), ...state, model, rho, lateShare(model.profile, minute));
}

export function ctmcTimeline(rateHome, rateAway, events, model, last = 90) {
  return timeline(rateHome, rateAway, events, { ...model, version: "inplay-v3" }, 0, last);
}

/** Keep completed matches on the historical 90/120-minute axis. While regulation is
 * running, plot stoppage goals on their own minutes and retain the pre-goal score. */
export function timeline(rateHome, rateAway, events, model, rho = 0, last = 90, extra = false, { live = false, reds } = {}) {
  if (live && !extra && last >= 90 + ADDED) return [];
  const time = e => live && !extra ? regulationMinute(e.minute, e.added) : e.minute;
  const ordered = [...events].sort((a, b) => time(a) - time(b));
  const state = [0, 0, 0, 0];
  const points = [];
  let index = 0;
  for (let minute = 0; minute <= last; minute++) {
    while (index < ordered.length && Math.min(time(ordered[index]), last) <= minute) {
      const e = ordered[index++];
      state[(e.kind === "goal" ? 0 : 2) + (e.side === "home" ? 0 : 1)]++;
    }
    // A summary can carry dismissals before we get their individual timestamps.
    if (minute === last && reds) [state[2], state[3]] = reds;
    const [home, draw, away] = minuteOutcome(rateHome, rateAway, minute, state, model, rho, extra, live && (!extra || minute === last));
    points.push({ minute, home, draw, away, score: [state[0], state[1]] });
  }
  return points;
}
