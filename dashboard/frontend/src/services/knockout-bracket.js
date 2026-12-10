import { stageKind } from "../../../shared/tournament-stages.js";
import { normalizeText } from "../model.js";

const STAGES = [
  { key: "round64", label: "Trente-deuxièmes de finale" },
  { key: "round32", label: "Seizièmes de finale" },
  { key: "round16", label: "Huitièmes de finale" },
  { key: "quarter", label: "Quarts de finale" },
  { key: "semi", label: "Demi-finales" },
  { key: "final", label: "Finale" },
];

const STAGE_ORDER = ["round64", "round32", "round16", "quarter", "semi", "final"];
const STAGE_ROUND_NAME = {
  round64: "1/32",
  round32: "1/16",
  round16: "1/8",
  quarter: "1/4",
  semi: "1/2",
  final: "Final",
  third: "Third place",
};

function matchExactKnockoutStage(name) {
  if (/^(?:1\/32|round of 64|trente deuxiemes de finale)$/.test(name)) return "round64";
  if (/^(?:1\/16|round of 32|seiziemes de finale)$/.test(name)) return "round32";
  if (/^(?:1\/8|round of 16|huitiemes de finale)$/.test(name)) return "round16";
  if (/^(?:1\/4|quarter ?finals?|quarts? de finale)$/.test(name)) return "quarter";
  if (/^(?:1\/2|semi ?finals?|demi finales?)$/.test(name)) return "semi";
  // The archives' names of the third-place match: « Third place match », « Third-place play-off », « Match for third place ».
  if (/^(?:third place(?: match| play ?off)?|match for third place|match pour la troisieme place|bronze)$/.test(name)) return "third";
  if (/^(?:final|finale|grand final)$/.test(name)) return "final";
  return null;
}

const KNOWN_BRACKET_PREFIX = /^(?:apertura|clausura|(?:(?:eastern|western)\s+)?conference|promotion(?: play ?offs?)?|relegation(?: play ?outs?| play ?offs?)?|play ?offs?|play ?outs?|championship|finals?)$/i;

function parsePrefixedKnockout(value) {
  const raw = String(value ?? "").trim();
  if (!raw) return null;
  const full = normalizeText(raw).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
  // Ordinary hyphenated round names like "Semi-final" or "Quarter-final" are unprefixed stages.
  const exact = matchExactKnockoutStage(full);
  if (exact) return { stage: exact, prefix: "" };
  // Spaced separator or colon ("Apertura - Quarter-finals", "Promotion Play-offs - Semi-final", "Play-offs: Final").
  const sep = /^(.+?)(?:\s+[-–—]\s+|\s*:\s*)(.+)$/.exec(raw);
  if (sep) {
    const normPrefix = normalizeText(sep[1]).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
    const suffix = normalizeText(sep[2]).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
    const stage = KNOWN_BRACKET_PREFIX.test(normPrefix) ? matchExactKnockoutStage(suffix) : null;
    if (stage) return { stage, prefix: sep[1].trim() };
  }
  // Space-separated known prefix + stage ("Apertura Final", "Apertura Semi-final", "Promotion Play-offs Final").
  const spaced = /^(.+?)\s+(1\/32|1\/16|1\/8|1\/4|1\/2|round of (?:64|32|16)|quarter[- ]?finals?|semi[- ]?finals?|grand[- ]?final|final|finale)$/i.exec(raw);
  if (spaced) {
    const normPrefix = normalizeText(spaced[1]).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
    const suffix = normalizeText(spaced[2]).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
    const stage = KNOWN_BRACKET_PREFIX.test(normPrefix) ? matchExactKnockoutStage(suffix) : null;
    if (stage) return { stage, prefix: spaced[1].trim() };
  }
  // Unspaced dash separator only when the left side is a known bracket prefix (rejects "1/4-final", "Qualifying-Final").
  const compactSep = /^([a-zA-Z ]+?)[-–—](.+)$/.exec(raw);
  if (compactSep) {
    const normPrefix = normalizeText(compactSep[1]).replace(/\s+/g, " ").trim();
    const suffix = normalizeText(compactSep[2]).replace(/[-–—]/g, " ").replace(/\s+/g, " ").trim();
    const stage = KNOWN_BRACKET_PREFIX.test(normPrefix) ? matchExactKnockoutStage(suffix) : null;
    if (stage) return { stage, prefix: compactSep[1].trim() };
  }
  return null;
}

/** Extract a sub-tournament prefix before a knockout stage (e.g. "Apertura - Quarter-finals" -> "Apertura"). */
export function knockoutBracketPrefix(value) {
  return parsePrefixedKnockout(value)?.prefix || "";
}

export function knockoutStage(value) {
  return parsePrefixedKnockout(value)?.stage || null;
}

const teamName = (value) => normalizeText(value).trim().replace(/\s+/g, " ");
const teamKey = (team) => team?.id ? "id:" + team.id : "name:" + teamName(team?.name);
const scorePair = (a, b) => Number.isInteger(a) && a >= 0 && Number.isInteger(b) && b >= 0 ? [a, b] : null;
const dateOrder = (a, b) => (a.date || "9999").localeCompare(b.date || "9999") || (a.number || 0) - (b.number || 0) || String(a.key).localeCompare(String(b.key));

const DAY = 86400000;
const noon = (day) => Date.parse(String(day).slice(0, 10) + "T12:00:00Z");
const fixtureStage = (round) => knockoutStage(round) ?? (stageKind(round) === "group" ? "group" : null);

/**
 * Attach the unique collected match in the same edition and day window. Keep the
 * archive's round, period scores and side order, including when native sides are reversed.
 */
export function attachNativeMatches(matches, nativeMatches, sameTeam = (a, b) => teamName(a) === teamName(b)) {
  const collected = (nativeMatches || []).flatMap((match) => {
    const home = match.home_team || match.home, away = match.away_team || match.away;
    if (!match.id || !match.date || !home?.name || !away?.name || match.status === "canceled") return [];
    return [{ match, home, away, at: noon(match.date), stage: fixtureStage(match.round_name || match.roundName) }];
  });
  const owners = new Map();
  const candidates = (matches || []).map((match) => {
    if (!match.date || match.status === "canceled") return null;
    const at = noon(match.date), stage = fixtureStage(match.roundName);
    const found = collected.filter((row) => Math.abs(row.at - at) <= DAY
      && (!stage || !row.stage || stage === row.stage)
      && ((sameTeam(row.home.name, match.home) && sameTeam(row.away.name, match.away)) ||
          (sameTeam(row.home.name, match.away) && sameTeam(row.away.name, match.home))));
    if (found.length !== 1) return null;
    const [candidate] = found;
    const id = candidate.match.id;
    owners.set(id, (owners.get(id) || 0) + 1);
    return candidate;
  });
  return (matches || []).map((match, index) => {
    const candidate = candidates[index];
    if (!candidate || owners.get(candidate.match.id) !== 1) return match;
    const { match: native, home, away } = candidate;
    const [first, second] = sameTeam(home.name, match.home) ? [home, away] : [away, home];
    return {
      ...match, id: native.id,
      homeImage: first.image_url || first.imageUrl || match.homeImage,
      awayImage: second.image_url || second.imageUrl || match.awayImage,
    };
  });
}

/** Combine both legs of a European tie, always scoring in the displayed team order. */
export function nativeKnockoutMatches(matches, rounds) {
  const ties = new Map();
  for (const match of matches || []) {
    const roundName =
      rounds?.[match.id]?.name ??
      (match.round_name != null ? String(match.round_name).trim() : "");
    const stage = knockoutStage(roundName);
    const home = match.home_team || match.home, away = match.away_team || match.away;
    if (!stage || !home?.name || !away?.name) continue;
    const a = teamKey(home), b = teamKey(away);
    if (!a || !b || a === b) continue;
    const key = stage + ":" + [a, b].sort().join("|");
    if (!ties.has(key)) ties.set(key, { key, stage, roundName, games: [] });
    ties.get(key).games.push({ match, home, away, a, b });
  }
  return [...ties.values()].flatMap((tie) => {
    const games = tie.games.sort((a, b) => dateOrder({ date: a.match.date, key: a.match.id }, { date: b.match.date, key: b.match.id }));
    if (games.length > 2) return [];
    const first = games[0], firstHome = first.a;
    const legs = games.map(({ match, home, away, a }) => {
      const finished = match.status === "finished" || match.finished === true;
      const raw = finished ? scorePair(match.score_home ?? home.score, match.score_away ?? away.score) : null;
      const score = raw && a !== firstHome ? [raw[1], raw[0]] : raw;
      return { id: match.id, date: match.date || "", home: home.name, away: away.name, score, status: finished ? "finished" : "scheduled" };
    });
    const complete = legs.every((leg) => leg.status === "finished" && leg.score) && (tie.stage === "final" ? legs.length === 1 : legs.length === 2);
    const score = complete ? legs.reduce((sum, leg) => [sum[0] + leg.score[0], sum[1] + leg.score[1]], [0, 0]) : null;
    const decider = games.at(-1);
    const rawPen = decider ? scorePair(decider.match.score_penalty_home, decider.match.score_penalty_away) : null;
    const penalties = complete && rawPen ? (decider.a !== firstHome ? [rawPen[1], rawPen[0]] : rawPen) : null;
    return [{ key: tie.key, id: tie.stage === "final" && legs.length === 1 ? legs[0].id : null, date: first.match.date || "", home: first.home.name, away: first.away.name, homeImage: first.home.image_url || first.home.imageUrl, awayImage: first.away.image_url || first.away.imageUrl, roundName: tie.roundName, score, penalties, status: complete ? "finished" : "scheduled", legs: tie.stage === "final" ? [] : legs }];
  });
}

function winner(match) {
  const pair = match.penalties && match.penalties[0] !== match.penalties[1] ? match.penalties : match.score;
  if (!pair || pair[0] === pair[1]) return null;
  return teamName(pair[0] > pair[1] ? match.home : match.away);
}
function predecessor(name, previous, used) {
  const reference = /^(?:winner|vainqueur)\s+(?:of\s+)?match\s*(\d+)$/i.exec(String(name).trim());
  const target = teamName(name);
  const candidates = previous.filter((match) => {
    if (used.has(match.key)) return false;
    if (reference) return match.number === Number(reference[1]);
    if (!target) return false;
    // A tie without a score (a walkover, a round to come) is its two teams': the one candidate links, two link nothing.
    const won = match.status === "finished" ? winner(match) : null;
    return won ? won === target : [teamName(match.home), teamName(match.away)].includes(target);
  });
  return candidates.length === 1 ? candidates[0] : null;
}

// A first knockout round the archives name without its size (1934's « Preliminary round », 1938's « First round »).
const FIRST_ROUND = /^(?:first|preliminary|1st) round$/i;

const pairKey = (match) => [teamName(match.home), teamName(match.away)].sort().join("|");

/**
 * A replayed tie as one tie (1934, 1938: « Quarter-finals, Replays »): the first match takes the replay's score, day and
 * notes, in its own team order, and is marked « match rejoué ». A replay whose first match the source does not hold is
 * left as it is, out of the bracket.
 */
export function mergeCupReplays(matches) {
  const rows = [...(matches || [])];
  const replays = new Map(), dropped = new Set();
  for (const match of rows) {
    const base = /^(.+?),?\s+replays?$/i.exec(String(match.roundName || "").trim())?.[1];
    if (!base || !knockoutStage(base) && !FIRST_ROUND.test(base)) continue;
    const first = rows.find((row) => row !== match && String(row.roundName || "").trim().toLowerCase() === base.toLowerCase() && pairKey(row) === pairKey(match) && !replays.has(row.key));
    if (!first) continue;
    const swapped = teamName(first.home) !== teamName(match.home);
    const turn = (pair) => (pair && swapped ? [pair[1], pair[0]] : pair);
    replays.set(first.key, {
      ...first, key: match.key, id: match.id, number: match.number,
      date: match.date, score: turn(match.score), penalties: turn(match.penalties), status: match.status,
      notes: [...new Set([...(match.notes || []), "match rejoué"])],
      replayOf: { id: first.id, date: first.date, score: first.score },
    });
    dropped.add(match.key);
  }
  return replays.size ? rows.flatMap((match) => (dropped.has(match.key) ? [] : [replays.get(match.key) || match])) : rows;
}

/** Connect rounds only when the source makes every displayed crossing unambiguous. */
export function buildKnockoutBracket(matches) {
  const groups = new Map(), thirdPlace = [], unnamed = [];
  for (const match of mergeCupReplays(matches)) {
    const stage = knockoutStage(match.roundName) || knockoutStage(match.round);
    if (!stage && !match.group && FIRST_ROUND.test(String(match.roundName || "").trim())) unnamed.push(match);
    if (!stage) continue;
    if (stage === "third") { thirdPlace.push(match); continue; }
    const rows = groups.get(stage) || [];
    rows.push(match);
    groups.set(stage, rows);
  }
  // That first round is the round before the first named one when it holds exactly twice its ties.
  const firstNamed = STAGES.findIndex((stage) => groups.has(stage.key));
  if (firstNamed > 0 && unnamed.length === groups.get(STAGES[firstNamed].key).length * 2) groups.set(STAGES[firstNamed - 1].key, unnamed);
  let rounds = STAGES.filter((stage) => groups.has(stage.key)).map((stage) => ({ ...stage, matches: [...groups.get(stage.key)].sort(dateOrder) }));
  let preliminary = null;
  const isUefaPlayoff =
    rounds.length > 1 &&
    rounds[0].key === "round32" &&
    rounds[1].key === "round16" &&
    rounds[0].matches.length === rounds[1].matches.length &&
    rounds[0].matches.some((match) => match.legs?.length);
  const isDomesticPlayIn = (() => {
    if (rounds.length <= 1 || rounds[0].key === "final" || rounds[0].matches.length > rounds[1].matches.length) {
      return false;
    }
    const r0Teams = new Set(rounds[0].matches.flatMap((m) => [teamName(m.home), teamName(m.away)]).filter(Boolean));
    const r1RawNames = rounds[1].matches.flatMap((m) => [m.home, m.away]).filter(Boolean);
    const r1Teams = new Set(r1RawNames.map((n) => teamName(n)).filter(Boolean));
    let advancing = 0, realByes = 0;
    for (const raw of r1RawNames) {
      const tn = teamName(raw);
      if (!tn) continue;
      if (r0Teams.has(tn)) advancing++;
      else if (!isPlaceholderName(raw)) realByes++;
    }
    const hasPlaceholder = r1RawNames.some((raw) => isPlaceholderName(raw));
    // Domestic play-in / Wild Card rounds where top seeds receive a bye into rounds[1]
    // (e.g. A-League & Serie B 2 QF -> 2 SF, Austrian BL 1 SF -> 1 Final, MLS 2 Wild Card -> 8 R16).
    return (advancing > 0 && realByes > 0) || (hasPlaceholder && realByes > 0 && rounds[0].matches.length < rounds[1].matches.length);
  })();
  if (isUefaPlayoff || isDomesticPlayIn) {
    preliminary = { ...rounds[0], label: "Barrages" };
    rounds = rounds.slice(1);
  }
  const ordered = rounds.map((round) => ({ ...round, matches: [...round.matches] }));
  let connected = ordered.length > 1;
  for (let index = ordered.length - 1; connected && index > 0; index--) {
    const current = ordered[index].matches, previous = ordered[index - 1].matches;
    if (previous.length !== current.length * 2) { connected = false; break; }
    const used = new Set(), reordered = [];
    for (const match of current) {
      for (const name of [match.home, match.away]) {
        const found = predecessor(name, previous, used);
        if (!found) { connected = false; break; }
        used.add(found.key);
        reordered.push(found);
      }
      if (!connected) break;
    }
    if (connected) ordered[index - 1].matches = reordered;
  }
  return { rounds: connected ? ordered : rounds, connected, preliminary, thirdPlace: thirdPlace.sort(dateOrder) };
}

export function bracketWinner(match) { return winner(match); }

/**
 * The bracket as two halves towards its final: per round, its first half on the left and its second on the right, in
 * bracket order; `half` slots a side; the final alone, the third-place match and the champion (the final's winner, by
 * the shoot-out when the score is level; nobody for a final unplayed or undecided). Null when the crossings are not
 * known or there is no final: the rounds are then listed one by one.
 */
export function bracketSides(bracket) {
  const rounds = bracket?.rounds || [], last = rounds.at(-1);
  if (!last || last.key !== "final" || last.matches.length !== 1 || (rounds.length > 1 && !bracket.connected)) return null;
  const sides = rounds.slice(0, -1);
  if (sides.some((round, index) => round.matches.length !== 2 ** (sides.length - index))) return null;
  const final = last.matches[0], won = final.status === "finished" ? winner(final) : null;
  return {
    half: sides.length ? sides[0].matches.length / 2 : 1,
    rounds: sides.map((round) => ({ key: round.key, label: round.label, left: round.matches.slice(0, round.matches.length / 2), right: round.matches.slice(round.matches.length / 2) })),
    final,
    third: bracket.thirdPlace?.[0] || null,
    champion: won ? (teamName(final.home) === won ? final.home : final.away) : null,
  };
}
export function bracketTeamLabel(name) {
  return String(name || "À déterminer")
    .replace(/^Winner Match (\d+)$/i, "Vainqueur match $1")
    .replace(/^Winner QF (\d+)$/i, "Vainqueur QF $1")
    .replace(/^Winner SF (\d+)$/i, "Vainqueur DF $1")
    .replace(/^Winner Group ([A-Z])$/i, "1er groupe $1")
    .replace(/^3rd Group /i, "3e groupe ");
}

/** Combine only explicitly identified, reversed home-and-away cup ties. */
export function combineCupLegs(matches) {
  const groups = new Map();
  for (const match of matches || []) {
    const stage = knockoutStage(match.roundName) || knockoutStage(match.round);
    if (!stage || stage === "final" || stage === "third") continue;
    const names = [teamName(match.home), teamName(match.away)];
    if (!names[0] || !names[1] || names[0] === names[1]) continue;
    const key = stage + ":" + [...names].sort().join("|");
    const rows = groups.get(key) || [];
    rows.push(match);
    groups.set(key, rows);
  }
  const replacements = new Map(), omitted = new Set();
  for (const rows of groups.values()) {
    if (rows.length !== 2) continue;
    const [first, second] = [...rows].sort(dateOrder);
    if (!first.date || !second.date || first.date === second.date || teamName(first.home) !== teamName(second.away) || teamName(first.away) !== teamName(second.home)) continue;
    const legs = [first, second].map((match, index) => ({
      ...(match.id && { id: match.id }),
      date: match.date, home: match.home, away: match.away, status: match.status,
      score: match.score ? (index === 1 ? [match.score[1], match.score[0]] : match.score) : null,
    }));
    const complete = legs.every((leg) => leg.status === "finished" && leg.score);
    const score = complete ? legs.reduce((sum, leg) => [sum[0] + leg.score[0], sum[1] + leg.score[1]], [0, 0]) : null;
    const penalties = second.penalties ? [second.penalties[1], second.penalties[0]] : null;
    replacements.set(first.key, { ...first, id: null, score, penalties, legs, status: complete ? "finished" : "scheduled" });
    omitted.add(second.key);
  }
  return (matches || []).flatMap((match) => omitted.has(match.key) ? [] : [replacements.get(match.key) || match]);
}

/** Preserve individual games when a newly discovered cup has no leg format. */
export function nativeSingleKnockoutMatches(matches, rounds) {
  return (matches || []).flatMap((match) => {
    const roundName =
      rounds?.[match.id]?.name ??
      (match.round_name != null ? String(match.round_name).trim() : "");
    const home = match.home_team || match.home, away = match.away_team || match.away;
    if (!knockoutStage(roundName) || !home?.name || !away?.name) return [];
    const finished = match.status === "finished" || match.finished === true;
    return [{
      key: "native:" + match.id,
      id: match.id,
      date: match.date || "",
      home: home.name,
      away: away.name,
      homeImage: home.image_url || home.imageUrl,
      awayImage: away.image_url || away.imageUrl,
      roundName,
      score: finished ? scorePair(match.score_home ?? home.score, match.score_away ?? away.score) : null,
      penalties: finished ? scorePair(match.score_penalty_home, match.score_penalty_away) : null,
      status: finished ? "finished" : "scheduled",
    }];
  });
}

// ---------------------------------------------------------------------------
// Domestic championship playoff brackets (GH #440 / VI-226)
// ---------------------------------------------------------------------------

const PLACEHOLDER_RE = /^(?:winner|loser|vainqueur|tbd|tbc|bye)\b/i;
const REGULAR_ROUND_RE = /^(?:\d+|(?:round|matchday|journ[eé]e|spieltag|giornata|jornada)\s*\d+)$/i;

const roundOf = (match, rounds) =>
  String(rounds?.[match.id]?.name ?? (match.round_name != null ? match.round_name : "")).trim();

const isPlaceholderName = (name) => {
  const text = String(name ?? "").trim();
  if (!text) return false;
  if (PLACEHOLDER_RE.test(text)) return true;
  if (!text.includes("/")) return false;
  const parts = text.split("/").map((p) => p.trim()).filter(Boolean);
  return parts.length >= 2 && parts.some((p) => PLACEHOLDER_RE.test(p));
};

const dayDiff = (a, b) => {
  const ta = noon(a), tb = noon(b);
  return Number.isFinite(ta) && Number.isFinite(tb) ? Math.abs(ta - tb) / DAY : Infinity;
};

/** Deduplicate identical (same date + same team pair) fixture rows, preferring named & scored rows. */
function dedupeDomesticMatches(matches, rounds) {
  const bySlot = new Map();
  const rankRow = (m) => {
    const rn = roundOf(m, rounds);
    const fin = m.status === "finished" || m.finished === true ? 1 : 0;
    const sc = Number.isInteger(m.score_home) && Number.isInteger(m.score_away) ? 1 : 0;
    return (knockoutStage(rn) ? 8 : rn ? 4 : 0) + fin * 2 + sc;
  };
  for (const match of matches || []) {
    if (!match || match.status === "canceled") continue;
    const home = match.home_team || match.home, away = match.away_team || match.away;
    if (!home?.name || !away?.name) continue;
    const a = teamKey(home), b = teamKey(away);
    if (!a || !b || a === b) continue;
    const day = String(match.date || "").slice(0, 10);
    const slot = day ? `${day}|${[a, b].sort().join("|")}` : `id:${match.id}`;
    const prev = bySlot.get(slot);
    if (!prev || rankRow(match) > rankRow(prev)) bySlot.set(slot, match);
  }
  return [...bySlot.values()];
}

function gameWinnerSide(match, aKey, firstHome) {
  const finished = match.status === "finished" || match.finished === true;
  if (!finished) return null;
  const home = match.home_team || match.home, away = match.away_team || match.away;
  const raw = scorePair(match.score_home ?? home?.score, match.score_away ?? away?.score);
  if (!raw) return null;
  const score = aKey !== firstHome ? [raw[1], raw[0]] : raw;
  const rawPen = scorePair(match.score_penalty_home, match.score_penalty_away);
  const pen = rawPen ? (aKey !== firstHome ? [rawPen[1], rawPen[0]] : rawPen) : null;
  const pair = pen && pen[0] !== pen[1] ? pen : score;
  if (pair[0] === pair[1]) return null;
  return pair[0] > pair[1] ? 0 : 1;
}

/** Combine 1-leg, 2-leg, or Best-of-3 domestic playoff tie into one KnockoutBracket match record. */
function buildDomesticTie(key, stage, roundName, rawGames, { isSeries = false } = {}) {
  const games = [...rawGames].sort((x, y) =>
    dateOrder({ date: x.match.date, key: x.match.id }, { date: y.match.date, key: y.match.id }),
  );
  if (!games.length || games.length > 3) return null;
  const first = games[0], firstHome = first.a;
  const legs = games.map(({ match, home, away, a }) => {
    const finished = match.status === "finished" || match.finished === true;
    const raw = finished ? scorePair(match.score_home ?? home.score, match.score_away ?? away.score) : null;
    const score = raw && a !== firstHome ? [raw[1], raw[0]] : raw;
    const rawPen = finished ? scorePair(match.score_penalty_home, match.score_penalty_away) : null;
    const penalties = rawPen && a !== firstHome ? [rawPen[1], rawPen[0]] : rawPen;
    return {
      id: match.id,
      date: match.date || "",
      home: home.name,
      away: away.name,
      score,
      penalties,
      status: finished ? "finished" : "scheduled",
    };
  });

  if (games.length === 1 && !isSeries) {
    const leg = legs[0];
    return {
      key,
      id: leg.id,
      date: leg.date,
      home: first.home.name,
      away: first.away.name,
      homeImage: first.home.image_url || first.home.imageUrl,
      awayImage: first.away.image_url || first.away.imageUrl,
      roundName: STAGE_ROUND_NAME[stage] || roundName,
      score: leg.score,
      penalties: leg.penalties,
      status: leg.status,
      legs: [],
    };
  }

  const series = games.length === 3 || isSeries;
  if (series) {
    const wins = [0, 0];
    for (const g of games) {
      const side = gameWinnerSide(g.match, g.a, firstHome);
      if (side === 0) wins[0]++;
      else if (side === 1) wins[1]++;
    }
    const decided = wins[0] >= 2 || wins[1] >= 2;
    const allFinished = legs.every((l) => l.status === "finished");
    const complete = decided || (games.length >= 3 && allFinished && wins[0] !== wins[1]);
    // Drop unplayed Game 3s once a Best-of-3 series is already decided (e.g. 2-0 sweep in MLS Round 1).
    const shownLegs = decided ? legs.filter((l) => l.status === "finished") : legs;
    return {
      key,
      id: null,
      date: first.match.date || "",
      home: first.home.name,
      away: first.away.name,
      homeImage: first.home.image_url || first.home.imageUrl,
      awayImage: first.away.image_url || first.away.imageUrl,
      roundName: STAGE_ROUND_NAME[stage] || roundName,
      score: complete ? wins : null,
      penalties: null,
      status: complete ? "finished" : "scheduled",
      legs: shownLegs,
      seriesFormat: "bo3",
    };
  }

  // Standard 2-legged tie (including 2-legged finals like Serie B & Austrian Bundesliga).
  const complete = legs.length === 2 && legs.every((l) => l.status === "finished" && l.score);
  const score = complete ? legs.reduce((sum, l) => [sum[0] + l.score[0], sum[1] + l.score[1]], [0, 0]) : null;
  const deciderPen = complete ? legs.at(-1)?.penalties || null : null;
  return {
    key,
    id: null,
    date: first.match.date || "",
    home: first.home.name,
    away: first.away.name,
    homeImage: first.home.image_url || first.home.imageUrl,
    awayImage: first.away.image_url || first.away.imageUrl,
    roundName: STAGE_ROUND_NAME[stage] || roundName,
    score,
    penalties: deciderPen,
    status: complete ? "finished" : "scheduled",
    legs,
  };
}

// Domestic leagues whose specific knockout stage uses Best-of-3 series (even if all ties finish 2-0 with no Game 3).
const BEST_OF_THREE_STAGES = { l_0eg6C9: new Set(["round16"]) };

/**
 * Reconstruct a verified post-regular elimination tree when a league's playoffs carry no round_name
 * (e.g. USL Championship 8->4->2->1, Canadian Premier League 2x2->1, MLS 2026 Bo3 + QF + SF placeholders).
 * Rejects round-robin split pools (Veikkausliiga, Besta deild, LigaPro) via the strict elimination invariant:
 * at most ONE club from any tie in wave w-1 may advance into wave w.
 */
function reconstructUnlabelledPlayoffTies(cleanMatches, rounds, options = {}) {
  const dated = cleanMatches
    .filter((m) => m.date)
    .sort((a, b) => dateOrder({ date: a.date, key: a.id }, { date: b.date, key: b.id }));
  if (!dated.length) return [];

  let candidates = [];
  let partialPreviewFallback = false;
  const regularDated = dated.filter((m) => REGULAR_ROUND_RE.test(roundOf(m, rounds)));
  if (regularDated.length > 0) {
    const lastRegDate = regularDated.at(-1).date;
    candidates = dated.filter((m) => !roundOf(m, rounds) && m.date > lastRegDate);
  } else {
    // Mode B: all matches unlabelled (e.g. MLS 2026). Use uniform SportScore regular-season played count
    // (when full-season fixtures are loaded) or explicit knockout placeholders ('Winner QF 1', etc.).
    const st = options.standings;
    let regularCount = null;
    let teamCount = 0;
    if (st?.source === "SportScore" && Array.isArray(st.tables) && st.tables.length) {
      const regTables = st.tables.filter((t) => !t.stage || t.stage === "regular");
      const allRows = (regTables.length ? regTables : st.tables).flatMap((t) => t.rows || []);
      const counts = new Set(allRows.map((r) => r.played).filter((p) => Number.isInteger(p) && p > 0));
      if (allRows.length >= 4 && counts.size === 1) {
        regularCount = [...counts][0];
        teamCount = allRows.length;
      }
    }
    if (regularCount != null) {
      const seen = new Map();
      const postReg = [];
      let reachedRegular = false;
      for (const m of dated) {
        const h = m.home_team || m.home, a = m.away_team || m.away;
        const hk = teamKey(h), ak = teamKey(a);
        const placeholder = isPlaceholderName(h.name) || isPlaceholderName(a.name);
        if (!placeholder && (seen.get(hk) || 0) >= regularCount && (seen.get(ak) || 0) >= regularCount) {
          reachedRegular = true;
          postReg.push(m);
        } else if (placeholder) {
          postReg.push(m);
        } else if (m.status === "finished" || m.finished === true) {
          seen.set(hk, (seen.get(hk) || 0) + 1);
          seen.set(ak, (seen.get(ak) || 0) + 1);
        }
      }
      if (reachedRegular) candidates = postReg;
    }
    if (!candidates.length) {
      const placeholders = dated.filter((m) => {
        const h = m.home_team || m.home, a = m.away_team || m.away;
        return isPlaceholderName(h.name) || isPlaceholderName(a.name);
      });
      if (placeholders.length >= 2) {
        const cutoff = noon(placeholders[0].date) - 21 * DAY;
        candidates = dated.filter((m) => noon(m.date) >= cutoff);
      } else if (
        regularCount != null &&
        regularCount >= 24 &&
        teamCount >= 4 &&
        dated.length < (teamCount * regularCount) / 2 &&
        dated.every((m) => m.status === "finished" || m.finished === true)
      ) {
        // Partial fixture preview of a completed unlabelled-playoff league (e.g. finished MLS Cup after Dec 18
        // when no placeholders remain): isolate trailing block after any >= 10-day post-regular break;
        // gated below on a strictly narrowing >= 3-round connected elimination bracket ending in 1 final.
        let splitIdx = 0;
        for (let i = 1; i < dated.length; i++) {
          if (dayDiff(dated[i - 1].date, dated[i].date) >= 10) splitIdx = i;
        }
        const tail = dated.slice(splitIdx);
        if (tail.length >= 7) {
          candidates = tail;
          partialPreviewFallback = true;
        }
      }
    }
  }

  if (!candidates.length) return [];

  // 1) Group consecutive meetings of the exact same team pair within <= 18 days into single ties.
  const ties = [];
  for (const m of candidates) {
    const home = m.home_team || m.home, away = m.away_team || m.away;
    const a = teamKey(home), b = teamKey(away);
    const pKey = [a, b].sort().join("|");
    const placeholder = isPlaceholderName(home.name) || isPlaceholderName(away.name);
    const existing = !placeholder
      ? ties.find((t) => !t.placeholder && t.pairKey === pKey && dayDiff(t.lastDate, m.date) <= 18)
      : null;
    if (existing) {
      existing.games.push({ match: m, home, away, a, b });
      if (m.date > existing.lastDate) existing.lastDate = m.date;
      continue;
    }
    ties.push({
      pairKey: pKey,
      a,
      b,
      placeholder,
      games: [{ match: m, home, away, a, b }],
      firstDate: m.date,
      lastDate: m.date,
    });
  }
  if (!ties.length || ties.some((t) => t.games.length > 3)) return [];

  // 2) Assign topological elimination depth from the end backwards on real-team ties:
  //    depth(T) = 0 if no later tie shares a club with T, else 1 + max(depth(later)).
  //    Placeholder ties ('Winner QF 1 vs Winner QF 2') sit at depth -1 if strictly after real depth-0 ties,
  //    or at depth 0 if on the same matchday window (<= 3 days) as real depth-0 ties.
  const realTies = ties.filter((t) => !t.placeholder);
  const phTies = ties.filter((t) => t.placeholder);
  if (!realTies.length) return [];

  const depth = new Map();
  // Sort descending by firstDate so every later tie's depth is known before earlier ties.
  const desc = [...realTies].sort((x, y) => y.firstDate.localeCompare(x.firstDate) || y.pairKey.localeCompare(x.pairKey));
  for (const tie of desc) {
    let maxNext = -1;
    const nextTies = [];
    for (const later of desc) {
      if (later === tie || later.firstDate <= tie.firstDate) continue;
      if (later.a === tie.a || later.b === tie.a || later.a === tie.b || later.b === tie.b) {
        nextTies.push(later);
        const d = depth.get(later) ?? 0;
        if (d > maxNext) maxNext = d;
      }
    }
    // Strict elimination invariant: at most ONE of {tie.a, tie.b} may ever play a later tie!
    // (In a round-robin split pool like Veikkausliiga / Besta deild, BOTH teams keep playing -> rejected!)
    const aAdvances = nextTies.some((n) => n.a === tie.a || n.b === tie.a);
    const bAdvances = nextTies.some((n) => n.a === tie.b || n.b === tie.b);
    if (aAdvances && bAdvances) return [];
    depth.set(tie, maxNext + 1);
  }

  // Align unfinished sibling branches whose next round is still a placeholder (e.g. QF 3 & QF 4 on Nov 2
  // whose successor is 'Winner QF 3 vs Winner QF 4' on Nov 16, while QF 1 & QF 2 already feed SF 1 on Nov 16):
  // a depth-0 tie sitting >= 5 days before the latest depth-0 tie and within <= 4 days of a depth-d tie joins depth d.
  const maxD0Date = realTies
    .filter((t) => depth.get(t) === 0)
    .reduce((mx, t) => (t.firstDate > mx ? t.firstDate : mx), "");
  if (maxD0Date) {
    for (const tie of realTies) {
      if (depth.get(tie) !== 0 || dayDiff(tie.firstDate, maxD0Date) < 5) continue;
      const peer = realTies.find((other) => depth.get(other) > 0 && dayDiff(tie.firstDate, other.firstDate) <= 4);
      if (peer) depth.set(tie, depth.get(peer));
    }
  }

  const maxDepth = Math.max(...depth.values());
  const byDepth = Array.from({ length: maxDepth + 1 }, (_, idx) =>
    realTies.filter((t) => depth.get(t) === maxDepth - idx),
  );

  // Place placeholder ties cleanly: same window (<= 3d) as depth-0 -> join last wave; strictly later -> split into
  // consecutive waves whenever adjacent placeholder dates are > 4 days apart (e.g. MLS SF + Final placeholders).
  if (phTies.length) {
    const lastRealWave = byDepth.at(-1);
    const lastRealDate = lastRealWave.reduce((mx, t) => (t.lastDate > mx ? t.lastDate : mx), "");
    const sameWindow = phTies.filter((t) => dayDiff(lastRealDate, t.firstDate) <= 3);
    const laterPh = phTies
      .filter((t) => dayDiff(lastRealDate, t.firstDate) > 3)
      .sort((x, y) => x.firstDate.localeCompare(y.firstDate) || x.pairKey.localeCompare(y.pairKey));
    if (sameWindow.length) lastRealWave.push(...sameWindow);
    if (laterPh.length) {
      const phWaves = [[laterPh[0]]];
      for (let i = 1; i < laterPh.length; i++) {
        const prevWave = phWaves.at(-1);
        if (dayDiff(prevWave.at(-1).firstDate, laterPh[i].firstDate) > 4) {
          phWaves.push([laterPh[i]]);
        } else {
          prevWave.push(laterPh[i]);
        }
      }
      byDepth.push(...phWaves);
    }
  }

  const waves = byDepth.filter((w) => w.length > 0);
  if (!waves.length) return [];
  // Reject a stray single 1-leg unlabelled postponed match after J34; require >= 2 legs or a placeholder tie for 1-wave brackets.
  if (waves.length === 1) {
    if (waves[0].length !== 1 || (waves[0][0].games.length < 2 && !waves[0][0].placeholder)) return [];
  }

  // Allow an initial play-in / Wild Card wave (e.g. MLS 2 Wild Card ties feeding into 8 Round-1 ties).
  let playInWave = null;
  let mainWaves = waves;
  if (waves.length >= 3 && waves[0].length < waves[1].length) {
    const w1Teams = new Set();
    for (const t of waves[1]) if (!t.placeholder) { w1Teams.add(t.a); w1Teams.add(t.b); }
    const validPlayIn = waves[0].every((t) => !t.placeholder && (w1Teams.has(t.a) !== w1Teams.has(t.b)));
    if (!validPlayIn) return [];
    playInWave = waves[0];
    mainWaves = waves.slice(1);
  }

  // Main waves must strictly narrow down to <= 2 ties (final or 2 semi-finals).
  if (partialPreviewFallback && (mainWaves.length < 3 || mainWaves.at(-1).length !== 1)) return [];
  if (mainWaves.at(-1).length > 2) return [];
  for (let i = 1; i < mainWaves.length; i++) {
    if (mainWaves[i].length >= mainWaves[i - 1].length) {
      return [];
    }
  }

  // Map waves to canonical knockout stages from the end backwards.
  const lastWave = mainWaves.at(-1);
  const lastIsSemi = lastWave.length === 2 || lastWave.some((t) => /\bqf\b/i.test(t.games[0].home.name + " " + t.games[0].away.name));
  const endIdx = STAGE_ORDER.indexOf(lastIsSemi ? "semi" : "final");
  const startIdx = endIdx - (mainWaves.length - 1);
  if (startIdx < 0) return [];

  const result = [];
  if (playInWave && startIdx > 0) {
    const playInStage = STAGE_ORDER[startIdx - 1];
    for (const tie of playInWave) {
      const built = buildDomesticTie(`dom:playin:${tie.pairKey}`, playInStage, STAGE_ROUND_NAME[playInStage], tie.games);
      if (built) result.push(built);
    }
  }
  const bo3Stages = BEST_OF_THREE_STAGES[options.competitionId];
  mainWaves.forEach((wave, wi) => {
    const stage = STAGE_ORDER[startIdx + wi];
    const isSeries = Boolean(bo3Stages?.has(stage)) || wave.some((t) => t.games.length === 3);
    for (const tie of wave) {
      const built = buildDomesticTie(`dom:${stage}:${tie.pairKey}`, stage, STAGE_ROUND_NAME[stage], tie.games, { isSeries });
      if (built) result.push(built);
    }
  });
  if (partialPreviewFallback && !buildKnockoutBracket(result).connected) return [];
  return result;
}

/** Attach unlabelled playoff matches (e.g. Championship 2nd SF, Liga MX 2nd SF & return legs)
 *  locally within each named knockout run (scoped by prefix and chronological window). */
function attachUnlabelledPlayoffMatches(namedItems, cleanMatches, rounds) {
  if (!namedItems.length) return namedItems;

  // Group named items into independent runs by (prefix, < 45-day gap) so Apertura & Clausura never interfere.
  const byPrefix = new Map();
  for (const it of namedItems) {
    const pk = it.prefix || "";
    if (!byPrefix.has(pk)) byPrefix.set(pk, []);
    byPrefix.get(pk).push(it);
  }
  const runs = [];
  for (const [prefix, items] of byPrefix.entries()) {
    const sorted = [...items].sort((x, y) =>
      dateOrder({ date: x.match.date, key: x.match.id }, { date: y.match.date, key: y.match.id }),
    );
    let cur = [];
    for (const it of sorted) {
      const prev = cur.at(-1);
      if (prev && prev.match.date && it.match.date && dayDiff(prev.match.date, it.match.date) >= 45) {
        runs.push({ prefix, items: cur });
        cur = [it];
      } else {
        cur.push(it);
      }
    }
    if (cur.length) runs.push({ prefix, items: cur });
  }

  const namedIds = new Set(namedItems.map((it) => it.match.id));
  const usedExtraIds = new Set();
  const allExtra = [];

  for (const { prefix, items } of runs) {
    const dated = items.map((it) => it.match.date).filter(Boolean).sort();
    if (!dated.length) continue;
    const minNoon = noon(dated[0]) - 5 * DAY;
    const maxNoon = noon(dated.at(-1)) + 21 * DAY;

    const stageByTeam = new Map();
    const stageWindows = new Map();
    for (const it of items) {
      const a = teamKey(it.home), b = teamKey(it.away);
      for (const tk of [a, b]) {
        if (!stageByTeam.has(tk)) stageByTeam.set(tk, new Set());
        stageByTeam.get(tk).add(it.stage);
      }
      const d = it.match.date || "";
      if (d) {
        const w = stageWindows.get(it.stage) || { min: d, max: d };
        if (d < w.min) w.min = d;
        if (d > w.max) w.max = d;
        stageWindows.set(it.stage, w);
      }
    }

    const unlabelled = cleanMatches
      .filter((m) => {
        if (namedIds.has(m.id) || usedExtraIds.has(m.id) || roundOf(m, rounds) || !m.date) return false;
        const t = noon(m.date);
        return Number.isFinite(t) && t >= minNoon && t <= maxNoon;
      })
      .sort((a, b) => dateOrder({ date: a.date, key: a.id }, { date: b.date, key: b.id }));

    const runExtra = [];
    for (const m of unlabelled) {
      const home = m.home_team || m.home, away = m.away_team || m.away;
      const a = teamKey(home), b = teamKey(away);
      const stagesA = stageByTeam.get(a), stagesB = stageByTeam.get(b);
      if (!stagesA && !stagesB) continue;

      // 1) If this exact pair already exists in a named OR previously inferred stage of this run within <= 14 days, attach as its return leg.
      const samePair = [...items, ...runExtra].find((it) => {
        const ia = teamKey(it.home), ib = teamKey(it.away);
        return ((ia === a && ib === b) || (ia === b && ib === a)) && dayDiff(it.match.date, m.date) <= 14;
      });
      if (samePair) {
        runExtra.push({ match: m, home, away, stage: samePair.stage, prefix: samePair.prefix, roundName: samePair.roundName });
        usedExtraIds.add(m.id);
        continue;
      }

      // 2) If both teams already played in the same earlier stage of this run (e.g. both won QF -> SF), place in next stage!
      const sharedStages = stagesA && stagesB ? [...stagesA].filter((s) => stagesB.has(s)) : [];
      const maxSharedIdx = sharedStages.reduce((best, s) => Math.max(best, STAGE_ORDER.indexOf(s)), -1);
      if (maxSharedIdx >= 0 && maxSharedIdx + 1 < STAGE_ORDER.length) {
        const nextStage = STAGE_ORDER[maxSharedIdx + 1];
        const latestShared = Math.max(
          ...[...items, ...runExtra]
            .filter((it) => it.stage === STAGE_ORDER[maxSharedIdx] && ([teamKey(it.home), teamKey(it.away)].includes(a) || [teamKey(it.home), teamKey(it.away)].includes(b)))
            .map((it) => noon(it.match.date)),
        );
        if (Number.isFinite(latestShared) && noon(m.date) > latestShared && noon(m.date) - latestShared <= 21 * DAY) {
          runExtra.push({ match: m, home, away, stage: nextStage, prefix, roundName: STAGE_ROUND_NAME[nextStage] });
          usedExtraIds.add(m.id);
          stageByTeam.get(a)?.add(nextStage);
          stageByTeam.get(b)?.add(nextStage);
          continue;
        }
      }

      // 3) If one team plays in a later stage of this run (e.g. Championship final) and this match sits
      //    within 5 days of an existing preceding stage window (e.g. 1/2), attach it to that stage!
      const laterStageIdx = Math.min(
        ...[...(stagesA || []), ...(stagesB || [])].map((s) => STAGE_ORDER.indexOf(s)).filter((i) => i > 0),
      );
      if (Number.isFinite(laterStageIdx) && laterStageIdx > 0) {
        const prevStage = STAGE_ORDER[laterStageIdx - 1];
        const win = stageWindows.get(prevStage);
        if (win && noon(m.date) >= noon(win.min) - 5 * DAY && noon(m.date) <= noon(win.max) + 5 * DAY) {
          runExtra.push({ match: m, home, away, stage: prevStage, prefix, roundName: STAGE_ROUND_NAME[prevStage] });
          usedExtraIds.add(m.id);
          if (!stageByTeam.has(a)) stageByTeam.set(a, new Set());
          if (!stageByTeam.has(b)) stageByTeam.set(b, new Set());
          stageByTeam.get(a).add(prevStage);
          stageByTeam.get(b).add(prevStage);
        }
      }
    }
    allExtra.push(...runExtra);
  }
  return [...namedItems, ...allExtra];
}

/** Split an unprefixed set of knockout items into chronological runs (gap >= 45 days with overlapping stages)
 *  and disjoint connected components (e.g. Serie B promotion Play-offs vs relegation Play-out). */
function splitUnprefixedTies(items) {
  if (!items.length) return [];
  const sorted = [...items].sort((x, y) =>
    dateOrder({ date: x.match.date, key: x.match.id }, { date: y.match.date, key: y.match.id }),
  );
  // 1) Chronological split on >= 45 day gap when both sides hold a final or repeating stage
  const chronoRuns = [[]];
  for (const item of sorted) {
    const cur = chronoRuns.at(-1);
    const prev = cur.at(-1);
    if (prev && dayDiff(prev.match.date, item.match.date) >= 45) {
      chronoRuns.push([item]);
    } else {
      cur.push(item);
    }
  }

  const out = [];
  chronoRuns.forEach((run, rIdx) => {
    // Combine into ties first per (stage, pair) inside this run
    const tiesMap = new Map();
    for (const it of run) {
      const a = teamKey(it.home), b = teamKey(it.away);
      const k = `${it.stage}:${[a, b].sort().join("|")}`;
      if (!tiesMap.has(k)) tiesMap.set(k, { key: `dom:${rIdx}:${k}`, stage: it.stage, roundName: it.roundName, games: [] });
      tiesMap.get(k).games.push({ match: it.match, home: it.home, away: it.away, a, b });
    }
    const ties = [];
    for (const t of tiesMap.values()) {
      const built = buildDomesticTie(t.key, t.stage, t.roundName, t.games);
      if (built) ties.push({ ...built, _stage: t.stage, _teams: [teamName(built.home), teamName(built.away)] });
    }
    if (!ties.length) return;

    // 2) Connected components split for disjoint brackets (e.g. Serie B promotion Play-offs + relegation Play-out,
    //    both once finished and while Promotion is still in 1/4+1/2 before its own final is scheduled).
    const finals = ties.filter((t) => t._stage === "final");
    const hasNonFinal = ties.some((t) => t._stage !== "final");
    if (finals.length > 0 && (finals.length > 1 || hasNonFinal)) {
      const visited = new Set();
      const components = [];
      for (const tie of ties) {
        if (visited.has(tie.key)) continue;
        const comp = [], queue = [tie];
        visited.add(tie.key);
        while (queue.length) {
          const cur = queue.shift();
          comp.push(cur);
          for (const other of ties) {
            if (visited.has(other.key)) continue;
            if (cur._teams.some((tn) => other._teams.includes(tn))) {
              visited.add(other.key);
              queue.push(other);
            }
          }
        }
        components.push(comp);
      }
      if (components.length > 1) {
        const isRealFinalOnly = (comp) =>
          comp.every((t) => t._stage === "final" && !isPlaceholderName(t.home) && !isPlaceholderName(t.away));
        const multiStageWithFinal = components.filter(
          (c) => c.some((t) => t._stage === "final") && c.some((t) => t._stage !== "final"),
        );
        const standaloneFinals = components.filter(isRealFinalOnly);
        const hasOtherStages = components.some((c) => c.some((t) => t._stage !== "final"));
        if (multiStageWithFinal.length > 1) {
          const groups = [...components].sort((a, b) => b.length - a.length || dateOrder(a[0], b[0]));
          groups.forEach((comp, ci) => {
            out.push({
              id: `run-${rIdx}-comp-${ci}`,
              label: ci === 0 ? "Play-offs" : "Barrage",
              matches: comp.map(({ _stage, _teams, ...rest }) => rest),
            });
          });
          return;
        }
        if (standaloneFinals.length > 0 && hasOtherStages) {
          const standaloneSet = new Set(standaloneFinals);
          const mainTies = components.filter((c) => !standaloneSet.has(c)).flat();
          out.push({
            id: `run-${rIdx}-comp-0`,
            label: "Play-offs",
            matches: mainTies.map(({ _stage, _teams, ...rest }) => rest),
          });
          standaloneFinals.forEach((comp, si) => {
            out.push({
              id: `run-${rIdx}-comp-${si + 1}`,
              label: "Barrage",
              matches: comp.map(({ _stage, _teams, ...rest }) => rest),
            });
          });
          return;
        }
      }
    }

    const label = chronoRuns.length === 2 ? (rIdx === 0 ? "Apertura" : "Clausura") : "Play-offs";
    out.push({
      id: `run-${rIdx}`,
      label,
      matches: ties.map(({ _stage, _teams, ...rest }) => rest),
    });
  });
  return out;
}

/**
 * Build one or more domestic championship playoff brackets ready for `<KnockoutBracket />`.
 * Returns `[{ id, label, matches }, ...]`, or `[]` when the edition has no verified knockout playoffs.
 */
export function domesticPlayoffBrackets(matches, rounds = {}, options = {}) {
  const clean = dedupeDomesticMatches(matches, rounds);
  if (!clean.length) return [];

  const namedItems = [];
  for (const m of clean) {
    const rn = roundOf(m, rounds);
    const stage = knockoutStage(rn);
    if (!stage) continue;
    const home = m.home_team || m.home, away = m.away_team || m.away;
    namedItems.push({ match: m, home, away, stage, prefix: knockoutBracketPrefix(rn), roundName: rn });
  }

  if (namedItems.length > 0) {
    const enriched = attachUnlabelledPlayoffMatches(namedItems, clean, rounds);
    const byPrefix = new Map();
    for (const it of enriched) {
      const pk = it.prefix || "";
      if (!byPrefix.has(pk)) byPrefix.set(pk, []);
      byPrefix.get(pk).push(it);
    }
    const brackets = [];
    for (const [prefix, items] of byPrefix.entries()) {
      if (prefix) {
        const tiesMap = new Map();
        for (const it of items) {
          const a = teamKey(it.home), b = teamKey(it.away);
          const k = `${it.stage}:${[a, b].sort().join("|")}`;
          if (!tiesMap.has(k)) tiesMap.set(k, { key: `dom:${prefix}:${k}`, stage: it.stage, roundName: it.roundName, games: [] });
          tiesMap.get(k).games.push({ match: it.match, home: it.home, away: it.away, a, b });
        }
        const ties = [...tiesMap.values()].map((t) => buildDomesticTie(t.key, t.stage, t.roundName, t.games)).filter(Boolean);
        if (ties.length) brackets.push({ id: normalizeText(prefix) || "playoffs", label: prefix, matches: ties });
      } else {
        brackets.push(...splitUnprefixedTies(items));
      }
    }
    // When one half of a two-tournament season is unprefixed ("Play-offs") and the other is prefixed
    // ("Clausura" or "Apertura", e.g. Argentina 2026), infer the complementary label cleanly.
    if (brackets.length === 2) {
      const labels = brackets.map((b) => String(b.label || "").toLowerCase());
      const poIdx = labels.indexOf("play-offs");
      if (poIdx !== -1) {
        const other = labels[1 - poIdx];
        if (other === "clausura") brackets[poIdx] = { ...brackets[poIdx], id: "apertura", label: "Apertura" };
        else if (other === "apertura") brackets[poIdx] = { ...brackets[poIdx], id: "clausura", label: "Clausura" };
      }
    }
    return brackets;
  }

  const inferred = reconstructUnlabelledPlayoffTies(clean, rounds, options);
  if (!inferred.length) return [];
  return [{ id: "playoffs", label: "Play-offs", matches: inferred }];
}

/** Fast check for whether a domestic league edition has verified knockout playoff matches. */
export function hasDomesticPlayoffs(matches, rounds = {}, options = {}) {
  return domesticPlayoffBrackets(matches, rounds, options).length > 0;
}
