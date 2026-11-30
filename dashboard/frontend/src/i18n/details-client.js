// Client-side on-demand detail dictionary loader, interpolator & render-time helpers (#111 / VI-62).
// Fetches /i18n/details/<lang>.json on language switch (0 bytes in client JS chunks for non-FR locales).
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import { formatOrdinal, pluralKey } from "./engine.js";
import detailsFr from "./details-fr.js";

const cache = new Map([["fr", detailsFr]]);
const inflight = new Map();

export function seedDetails(lang, data) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return;
  if (data && typeof data === "object") cache.set(code, data);
}

export async function loadDetails(lang) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === DEFAULT_LANGUAGE) return detailsFr;
  if (cache.has(code)) return cache.get(code);
  if (typeof fetch !== "function" || typeof window === "undefined") return detailsFr;
  if (inflight.has(code)) return inflight.get(code);
  const promise = fetch(`/i18n/details/${code}.json`, { credentials: "same-origin" })
    .then((res) => (res.ok ? res.json() : null))
    .then((data) => {
      if (data && typeof data === "object") {
        cache.set(code, data);
        return data;
      }
      return detailsFr;
    })
    .catch(() => detailsFr)
    .finally(() => {
      inflight.delete(code);
    });
  inflight.set(code, promise);
  return promise;
}

export function translateDetail(details, key, vars) {
  const raw = details?.[key] ?? detailsFr[key] ?? key;
  if (!vars || typeof raw !== "string") return raw;
  return raw.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) =>
    vars[name] === undefined || vars[name] === null ? match : String(vars[name]),
  );
}

export const normalizeSpaces = (value) =>
  String(value ?? "").replace(/[\u00a0\u2009\u202f]/g, " ");

const dateFormatCache = new Map();
function getDateFormatter(locale, options) {
  const key = `${locale}:${JSON.stringify(options)}`;
  let fmt = dateFormatCache.get(key);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat(locale, options);
    dateFormatCache.set(key, fmt);
  }
  return fmt;
}

export function formatClock(value, locale = "fr-FR", timeZone = "Europe/Paris") {
  const dateObj = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(dateObj.getTime())) return "";
  return normalizeSpaces(
    getDateFormatter(locale, { hour: "2-digit", minute: "2-digit", timeZone }).format(dateObj),
  );
}

export function formatLocalizedDate(value, locale = "fr-FR", options = { day: "numeric", month: "short", timeZone: "Europe/Paris" }) {
  if (!value) return "";
  const dateObj =
    value instanceof Date
      ? value
      : new Date(typeof value === "string" && !value.includes("T") ? `${value}T12:00:00Z` : value);
  if (Number.isNaN(dateObj.getTime())) return "";
  return normalizeSpaces(getDateFormatter(locale, options).format(dateObj));
}

export function formatShortDate(value, locale = "fr-FR") {
  return (
    formatLocalizedDate(value, locale, {
      day: "numeric",
      month: "short",
      year: "numeric",
      timeZone: "Europe/Paris",
    }) || "—"
  );
}

// Lookup maps from canonical French service labels to t() or td() keys.
// Keeping service modules untouched preserves all existing service unit tests and canonical <Term> glossary keys.
const MATCH_STAT_T_KEYS = Object.freeze({
  Possession: "home.statPossession",
  Tirs: "metrics.shots",
  "Tirs cadrés": "metrics.shotsOnTarget",
  "Tirs non cadrés": "metrics.src.shotsOffTarget",
  "Tirs contrés": "metrics.src.blockedShots",
  "Grosses occasions": "home.statBigChances",
  "Grosses occasions manquées": "metrics.src.bigChancesMissed",
  "Montants touchés": "metrics.src.hitWoodwork",
  "Buts attendus · xG": "metrics.xg",
  "xG hors penalty": "metrics.npxg",
  "xG cadrés · xGOT": "metrics.xgot",
  "Passes tentées": "metrics.passesAttempted",
  "Passes réussies": "metrics.passesAccurate",
  "Passes longues réussies": "metrics.src.accurateLongBalls",
  "Centres réussis": "metrics.src.accurateCrosses",
  "Ballons dans la surface adverse": "metrics.src.touchesOppBox",
  Corners: "metrics.src.corners",
  "Duels gagnés": "metrics.duelsWon",
  "Duels au sol gagnés": "metrics.src.groundDuelsWon",
  "Duels aériens gagnés": "metrics.src.aerialDuelsWon",
  "Dribbles réussis": "metrics.dribbles",
  Tacles: "metrics.tackles",
  Interceptions: "metrics.interceptions",
  Dégagements: "metrics.clearances",
  "Tirs bloqués": "metrics.blocks",
  Arrêts: "metrics.saves",
  "Fautes commises": "metrics.fouls",
  "Hors-jeu": "metrics.src.offsides",
  Récupérations: "metrics.recoveries",
  Min: "report.minShort",
  "Note Vega": "common.vegaGrade",
  B: "report.goalsShort",
  PD: "report.assistsShort",
  "Tirs (cadrés)": "home.shotsOnTargetPair",
  "Occasions créées": "metrics.chancesCreated",
});

const MATCH_STAT_TD_KEYS = Object.freeze({
  "Tirs dans la surface": "match.stat.shotsInsideBox",
  "Tirs hors surface": "match.stat.shotsOutsideBox",
  "xG dans le jeu": "match.stat.xgOpenPlay",
  "xG sur phase arrêtée": "match.stat.xgSetPlay",
  "Passes dans le camp adverse": "match.stat.oppHalfPasses",
  "Passes dans son camp": "match.stat.ownHalfPasses",
  Touches: "match.stat.throwIns",
  "Cartons jaunes": "match.stat.yellowCards",
  "Cartons rouges": "match.stat.redCards",
  "Passes adverses par action défensive · PPDA": "match.stat.ppda",
  "Ballons gagnés dans le tiers offensif": "match.stat.possWonAtt3rd",
  "Ballons gagnés au milieu": "match.stat.possWonMid3rd",
  "Ballons gagnés dans son tiers": "match.stat.possWonDef3rd",
  "Entrées dans le dernier tiers": "match.stat.finalThirdEntries",
  "Entrées dans la surface": "match.stat.boxEntries",
  "Points / match": "match.stat.pointsPerMatch",
  "Buts marqués / match": "match.stat.goalsForPerMatch",
  "Buts encaissés / match": "match.stat.goalsAgainstPerMatch",
  "xG pour / match": "match.stat.xgForPerMatch",
  "xG contre / match": "match.stat.xgAgainstPerMatch",
  "Tirs / match": "match.stat.shotsPerMatch",
  "Possession moyenne (%)": "match.stat.avgPossessionPct",
  "Passes par action": "match.stat.passesPerSeq",
  "Attaques directes": "match.stat.directAttacks",
  "Réussite des passes": "match.stat.passSuccess",
  "Passes vers l’avant": "match.progPassesLabel",
  "Courses vers l’avant": "match.stat.progCarries",
  "Actions menant à un tir": "match.scaLabel",
  "Actions menant à un but": "match.stat.gca",
  "Passes clés": "match.stat.keyPasses",
  "Territoire (field tilt)": "match.stat.fieldTilt",
  "Ballons repris haut": "match.stat.highTurnovers",
  "Repris dans les 5 s": "match.stat.counterpress5s",
  "Valeur offensive": "match.stat.vaepOff",
  "Valeur défensive": "match.stat.vaepDef",
  Fautes: "match.stat.foulsShort",
  "Tacles + interc.": "match.tacklesIntercShort",
  "Tacles et interceptions réunis.": "match.tacklesIntercHint",
});

export function localizeMatchStatLabel(raw, t, td) {
  if (!raw) return "";
  if (MATCH_STAT_T_KEYS[raw] && t) return t(MATCH_STAT_T_KEYS[raw]);
  if (MATCH_STAT_TD_KEYS[raw] && td) return td(MATCH_STAT_TD_KEYS[raw]);
  return raw;
}

const MATCH_GROUP_T_KEYS = Object.freeze({
  Possession: "home.statPossession",
  Duels: "metrics.group.duels",
  Passes: "metrics.group.passes",
  Défense: "metrics.group.defense",
  Création: "metrics.preset.creation",
});

const MATCH_GROUP_TD_KEYS = Object.freeze({
  Tirs: "match.group.shots",
  "Buts attendus": "match.group.expectedGoals",
  "Pressing et territoire": "match.group.pressing",
  Discipline: "match.discipline",
  "Autres indicateurs": "match.group.other",
  Construction: "match.group.buildup",
  Progression: "match.group.progression",
  "Valeur des actions": "match.group.actionValues",
});

export function localizeMatchGroupTitle(raw, t, td) {
  if (!raw) return "";
  if (MATCH_GROUP_T_KEYS[raw] && t) return t(MATCH_GROUP_T_KEYS[raw]);
  if (MATCH_GROUP_TD_KEYS[raw] && td) return td(MATCH_GROUP_TD_KEYS[raw]);
  return raw;
}

export function localizePeriodLabel(raw, t, td) {
  if (!raw) return "";
  switch (raw) {
    case "All":
    case "all":
    case "Match":
      return t ? t("metrics.periodShort.All") : raw;
    case "FirstHalf":
    case "first_half":
    case "1re mi-temps":
      return t ? t("metrics.periodShort.FirstHalf") : raw;
    case "SecondHalf":
    case "second_half":
    case "2e mi-temps":
      return t ? t("metrics.periodShort.SecondHalf") : raw;
    case "ExtraFirstHalf":
    case "extra_first_half":
    case "Prol. 1re mi-temps":
      return t ? t("metrics.periodShort.ExtraFirstHalf") : raw;
    case "ExtraSecondHalf":
    case "extra_second_half":
    case "Prol. 2e mi-temps":
      return t ? t("metrics.periodShort.ExtraSecondHalf") : raw;
    case "ExtraTime":
    case "extra_time":
    case "Prolongation":
      return td ? td("match.extraTime") : raw;
    case "Penalties":
    case "penalties":
    case "Tirs au but":
      return td ? td("match.shootoutTitle") : raw;
    default:
      return raw;
  }
}

const EXACT_STAGE_TD_KEYS = Object.freeze({
  "Prochaine journée": "comp.round.nextMatchday",
  "Journée non renseignée": "comp.round.unknownMatchday",
  "Tour préliminaire": "comp.round.prelimRound",
  Barrages: "comp.round.playoffs",
  "Phase de groupes": "comp.round.groupStage",
  "Second tour": "comp.round.secondRound",
  "2e tour": "comp.round.secondRoundShort",
  "Poule finale": "comp.round.finalPool",
  "Trente-deuxièmes de finale": "comp.round.r64",
  "Seizièmes de finale": "comp.round.r32",
  "16e de finale": "comp.round.r32",
  "Huitièmes de finale": "comp.round.r16",
  "Huitième de finale": "comp.round.r16",
  "8e de finale": "comp.round.r16",
  "Quarts de finale": "comp.round.qf",
  "Quart de finale": "comp.round.qf",
  "Demi-finales": "comp.round.sf",
  "Demi-finale": "comp.round.sf",
  Finale: "comp.round.final",
  "Match pour la troisième place": "comp.round.thirdPlace",
  "Match pour la 3e place": "comp.round.thirdPlace",
  "Match pour la 3ᵉ place": "comp.round.thirdPlace",
  "3e place": "comp.round.thirdPlaceShort",
  "32es": "comp.round.r64Short",
  "16es": "comp.round.r32Short",
  "8es": "comp.round.r16Short",
  Quarts: "comp.round.qfShort",
  Demies: "comp.round.sfShort",
  Vainqueur: "comp.round.winner",
});

const FRENCH_MONTHS = Object.freeze({
  janvier: 0,
  février: 1,
  mars: 2,
  avril: 3,
  mai: 4,
  juin: 5,
  juillet: 6,
  août: 7,
  septembre: 8,
  octobre: 9,
  novembre: 10,
  décembre: 11,
});

function localizeSingleStage(part, td, locale) {
  const s = String(part || "").trim();
  if (!s) return "";
  if (EXACT_STAGE_TD_KEYS[s]) return td(EXACT_STAGE_TD_KEYS[s]);

  let m;
  if ((m = /^(\d+)(?:ʳᵉ|re|ᵉ|e)\s+journée$/i.exec(s))) {
    const num = Number(m[1]);
    return num === 1 ? td("comp.round.matchdayFirst") : td("comp.round.matchdayOrd", { num });
  }
  if ((m = /^Journée\s+(\d+)$/i.exec(s))) {
    return td("comp.round.matchdayNum", { num: Number(m[1]) });
  }
  if ((m = /^Semaine du (\d{2})\/(\d{2})\/(\d{4})$/.exec(s))) {
    const formatted = formatLocalizedDate(`${m[3]}-${m[2]}-${m[1]}`, locale, {
      day: "numeric",
      month: "short",
      year: "numeric",
      timeZone: "UTC",
    });
    return td("comp.round.weekOf", { date: formatted || `${m[1]}/${m[2]}/${m[3]}` });
  }
  if ((m = /^Groupe\s+(.+)$/i.exec(s))) {
    return td("comp.round.group", { name: m[1].trim() });
  }
  if ((m = /^Tour préliminaire\s+(\d+)$/i.exec(s))) {
    return td("comp.round.prelimRoundNum", { num: Number(m[1]) });
  }
  if ((m = /^Tour\s+(\d+)$/i.exec(s))) {
    return td("comp.round.roundNum", { num: Number(m[1]) });
  }
  if ((m = /^([A-Za-zÀ-ÿ]+)\s+(\d{4})$/.exec(s))) {
    const monthIndex = FRENCH_MONTHS[m[1].toLowerCase()];
    if (monthIndex != null) {
      const formatted = formatLocalizedDate(new Date(Date.UTC(Number(m[2]), monthIndex, 15)), locale, {
        month: "long",
        year: "numeric",
        timeZone: "UTC",
      });
      return formatted ? formatted[0].toUpperCase() + formatted.slice(1) : s;
    }
  }
  return s;
}

export function localizeRoundLabel(raw, td, locale = "fr-FR") {
  const s = String(raw || "").trim();
  if (!s || !td) return s;
  if (EXACT_STAGE_TD_KEYS[s]) return td(EXACT_STAGE_TD_KEYS[s]);

  let m;
  if ((m = /^Play-offs · (.+)$/.exec(s))) {
    return td("comp.round.playoffsPrefix", { label: localizeRoundLabel(m[1], td, locale) });
  }
  if ((m = /^Phase de ligue · (\d+)(?:ʳᵉ|re|ᵉ|e)\s+journée$/i.exec(s))) {
    const num = Number(m[1]);
    return num === 1
      ? td("comp.round.leaguePhaseFirst")
      : td("comp.round.leaguePhaseRound", { num });
  }
  if ((m = /^Groupe\s+([A-Z0-9]+)\s*·\s*Barrage$/i.exec(s))) {
    return td("comp.round.groupPlayoff", { name: m[1] });
  }
  if ((m = /^Phase de groupes · Journée (\d+)$/i.exec(s))) {
    return td("comp.round.groupStageRound", { num: Number(m[1]) });
  }
  if (s.includes(" · ")) {
    return s
      .split(" · ")
      .map((part) => localizeSingleStage(part, td, locale))
      .join(" · ");
  }
  return localizeSingleStage(s, td, locale);
}

export function localizeMatchdaySummary(group, td, locale = "fr-FR") {
  const matches = group?.matches || [];
  if (!matches.length) return "";
  const times = matches
    .map((m) => Date.parse(m.time_utc || m.timeUtc || m.date || ""))
    .filter((time) => Number.isFinite(time));
  let days = "";
  if (times.length) {
    const fmt = getDateFormatter(locale, { timeZone: "Europe/Paris", day: "numeric", month: "short" });
    const first = normalizeSpaces(fmt.format(new Date(Math.min(...times))));
    const last = normalizeSpaces(fmt.format(new Date(Math.max(...times))));
    days = first === last ? first : `${first} – ${last}`;
  }
  const n = matches.length;
  const played = matches.filter((m) => m.status === "finished" || m.finished === true).length;
  const state =
    played === n
      ? td(pluralKey("match.matchesPlayed", n), { count: n })
      : played
        ? td("match.playedOf", { played, total: n })
        : td(pluralKey("match.matchesUpcoming", n), { count: n });
  return days ? `${days} · ${state}` : state;
}

export function localizeLiveStatus(status, t, td) {
  if (!status) return null;
  const labelMap = {
    "Résultat provisoire": td("match.live.provisionalResult"),
    "Match arrêté": td("match.live.matchAbandoned"),
    "Mi-temps": td("match.live.halfTime"),
    "En direct · Tirs au but": td("match.live.liveShootout"),
    "En direct": t("common.live"),
  };
  const clockMap = {
    Terminé: t("common.finished"),
    Arrêté: td("match.live.abandoned"),
    "Mi-temps": td("match.live.halfTime"),
    "Tirs au but": td("match.shootoutTitle"),
    "En direct": t("common.live"),
  };
  let label = labelMap[status.label] || status.label;
  if (/^En direct · /.test(status.label) && !labelMap[status.label]) {
    label = td("match.live.liveClock", { clock: status.label.replace(/^En direct · /, "") });
  }
  return {
    ...status,
    label,
    clock: clockMap[status.clock] || status.clock,
    period: status.period ? localizePeriodLabel(status.period, t, td) : null,
  };
}

export function localizeLiveLabel(raw, t, td) {
  if (!raw) return "";
  switch (raw) {
    case "Coup d’envoi":
      return td("match.live.kickoff");
    case "Mi-temps":
      return td("match.live.halfTime");
    case "Prolongation":
      return td("match.extraTime");
    case "Tirs au but":
      return td("match.shootoutTitle");
    case "Fin du match":
      return td("match.live.fullTime");
    case "Match arrêté":
      return td("match.live.matchAbandoned");
    case "But":
      return t("common.goal");
    case "But contre son camp":
      return td("match.live.ownGoal");
    case "But sur penalty":
      return td("match.live.penaltyGoal");
    case "Penalty manqué":
      return td("match.live.missedPenalty");
    case "Carton jaune":
      return td("match.yellowCard");
    case "Carton rouge":
      return td("match.redCard");
    case "Remplacement":
      return td("match.live.substitution");
    case "Décision vidéo":
      return td("match.live.varDecision");
    default:
      return raw;
  }
}

export function localizeLiveDetail(raw, td) {
  if (!raw) return raw;
  if (raw === "Annulé (VAR)") return td("match.live.cancelledVar");
  if (raw === "Penalty") return td("match.live.penalty");
  if (raw === "Contre son camp") return td("match.live.ownGoalShort");
  if (raw.startsWith("à la place de ")) return td("match.live.subFor", { player: raw.slice(14) });
  if (raw.startsWith("Passe de ")) return td("match.live.assistBy", { player: raw.slice(9) });
  return raw;
}

export function localizeCountdown(kickoff, now, td) {
  const at = Date.parse(kickoff || "");
  if (!Number.isFinite(at) || !Number.isFinite(now) || at <= now) return null;
  const minutes = Math.ceil((at - now) / 60000);
  if (minutes < 60) return td("match.preview.inMinutes", { minutes: Math.max(1, minutes) });
  if (minutes < 24 * 60) {
    return td("match.preview.inHoursMinutes", {
      hours: Math.floor(minutes / 60),
      minutes: String(minutes % 60).padStart(2, "0"),
    });
  }
  return td("match.preview.inDays", { days: Math.floor(minutes / (24 * 60)) });
}

export function localizeHeadToHeadNote(note, td) {
  if (!note || !td) return note;
  let m;
  if ((m = /^(.+) reste sur (\d+) victoires de suite contre (.+)\.$/.exec(note))) {
    return td("match.h2hWinsStreak", { team: m[1], count: m[2], other: m[3] });
  }
  if ((m = /^Les (\d+) dernières confrontations se sont terminées sur un nul\.$/.exec(note))) {
    return td("match.h2hDrawsStreak", { count: m[1] });
  }
  if ((m = /^(.+) n’a battu (.+) dans aucune des (\d+) confrontations collectées\.$/.exec(note))) {
    return td("match.h2hNeverBeat", { team: m[1], other: m[2], count: m[3] });
  }
  if ((m = /^(.+) n’a plus battu (.+) depuis (\d+) confrontations\.$/.exec(note))) {
    return td("match.h2hWinlessStreak", { team: m[1], other: m[2], count: m[3] });
  }
  return note;
}

export function localizeElevenWords(words, td) {
  switch (words) {
    case "proche de l'habituel":
    case "proche de l’habituel":
      return td("match.preview.elevenSame");
    case "plus fort que l'habituel":
    case "plus fort que l’habituel":
      return td("match.preview.elevenUp");
    case "nettement plus fort que l'habituel":
    case "nettement plus fort que l’habituel":
      return td("match.preview.elevenStrongUp");
    case "moins fort que l'habituel":
    case "moins fort que l’habituel":
      return td("match.preview.elevenDown");
    case "nettement moins fort que l'habituel":
    case "nettement moins fort que l’habituel":
      return td("match.preview.elevenStrongDown");
    default:
      return words;
  }
}

export function localizeCupNote(note, td) {
  if (!note || !td) return note;
  if (note === "après prolongation") return td("cup.noteExtraTime");
  if (note === "match rejoué") return td("cup.noteReplay");
  if (note === "tirs au but") return td("cup.noteShootout");
  return note;
}

export function localizeNationsColumn(column, td, lang) {
  const { key } = column;
  if (key === "qf") {
    return {
      ...column,
      label: td("comp.round.qfShort"),
      range: td("comp.nations.col.firstOrSecond"),
      title: td("comp.nations.title.qf"),
    };
  }
  if (key === "stay") {
    return {
      ...column,
      label: td("comp.nations.col.stay"),
      range: formatOrdinal(3, lang),
      title: td("comp.nations.title.stay"),
    };
  }
  if (key === "barrage") {
    return {
      ...column,
      label: td("comp.nations.col.playoff"),
      title: td("comp.nations.title.barrage"),
    };
  }
  if (key === "relegated") {
    return {
      ...column,
      label: td("comp.nations.col.relegated"),
      range: td("comp.nations.col.direct"),
      title: td("comp.nations.title.relegated"),
    };
  }
  if (key === "sf") {
    return { ...column, label: td("comp.nations.col.finalFour"), title: td("comp.nations.title.sf") };
  }
  if (key === "final") {
    return { ...column, label: td("comp.round.final"), title: td("comp.nations.title.final") };
  }
  if (key === "win") {
    return { ...column, label: td("comp.round.winner"), title: td("comp.nations.title.win") };
  }
  if (key === "next_a" || key === "next_b" || key === "next_c") {
    const leagueLetter = key.slice(-1).toUpperCase();
    return {
      ...column,
      label: td("comp.nations.col.inLeague", { league: leagueLetter }),
      title: td("comp.nations.title.nextLeague", { league: leagueLetter }),
    };
  }
  const placeIndex = { first: 1, second: 2, third: 3, fourth: 4 }[key];
  if (placeIndex) {
    const ord = formatOrdinal(placeIndex, lang);
    let range = column.range;
    if (range === "monte") range = td("comp.nations.col.promoted");
    else if (range === "reste") range = td("comp.nations.col.stays");
    else if (range && range.startsWith("barrage ")) {
      range = td("comp.nations.col.playoffPair", { pair: range.slice(8) });
    }
    return {
      ...column,
      label: ord,
      range,
      title:
        key === "fourth" && !column.range
          ? td("comp.nations.title.fourth")
          : td("comp.nations.title.place", { place: ord }),
    };
  }
  return column;
}

const RESULT_LETTER = Object.freeze({
  fr: { V: "V", N: "N", D: "D" },
  en: { V: "W", N: "D", D: "L" },
  es: { V: "V", N: "E", D: "D" },
  de: { V: "S", N: "U", D: "N" },
  it: { V: "V", N: "P", D: "S" },
  nl: { V: "W", N: "G", D: "V" },
  pt: { V: "V", N: "E", D: "D" },
  ru: { V: "В", N: "Н", D: "П" },
});

export function localizeResultLetter(code, lang = DEFAULT_LANGUAGE) {
  const normalized = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return RESULT_LETTER[normalized]?.[code] || code;
}

export function localizeResultWord(code, t) {
  if (code === "V") return t("filters.result.win");
  if (code === "N") return t("filters.result.draw");
  if (code === "D") return t("filters.result.loss");
  return code;
}

/* ----------------------------------------------------- Club Detail helpers */

const CLUB_METRIC_INFO_KEYS = new Set([
  "xpts",
  "xgPerShot",
  "finishing",
  "keeper",
  "placement",
  "fieldTilt",
  "directness",
  "ppda",
  "defActions",
]);

export function localizeClubMetricLabel(key, td, fallback) {
  if (!key) return fallback || "";
  if (!td) return fallback || key;
  const msgKey = `club.metric.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback || key;
}

export function localizeClubMetricShortLabel(key, td, fallback) {
  const full = localizeClubMetricLabel(key, td, fallback);
  if (!td) return full.replace(" / match", "").replace(" (hors penalty)", "");
  return full
    .replace(td("club.perMatchSuffix"), "")
    .replace(td("club.nonPenSuffix"), "")
    .trim();
}

export function localizeClubMetricInfo(key, td, fallback) {
  if (!key || !CLUB_METRIC_INFO_KEYS.has(key) || !td) return fallback;
  const msgKey = `club.metricInfo.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback;
}

export function localizeClubFamily(key, td, fallback) {
  if (!key || !td) return fallback || key || "";
  const msgKey = `club.family.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback || key;
}

export function localizeClubPhase(key, td, fallback) {
  if (!key || !td) return fallback || key || "";
  const msgKey = `club.phase.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback || key;
}

export function localizeReferentialLabel(label, td, t) {
  if (!label) return "";
  if (label === "Europe · niveau comparable" && td) {
    return `${td("club.ref.europe")} · ${td("club.ref.comparableLevel")}`;
  }
  if (label === "Top 7 Europe + UEFA" && t) {
    return t("home.top7Europe");
  }
  return label;
}

export function localizeStyleAxis(axis, td) {
  if (!axis || !td) return axis;
  const lowKey = `club.axis.${axis.key}.low`;
  const highKey = `club.axis.${axis.key}.high`;
  const low = td(lowKey);
  const high = td(highKey);
  return {
    ...axis,
    low: low && low !== lowKey ? low : axis.low,
    high: high && high !== highKey ? high : axis.high,
  };
}

const FRENCH_SITUATION_TO_KEY = Object.freeze({
  "Jeu placé": "open",
  "Contre-attaque": "fastBreak",
  Corner: "corner",
  "Autre CPA": "setPiece",
  "Coup franc direct": "freeKick",
  Penalty: "penalty",
});

export function localizeSituationKey(key, td, fallback) {
  if (!key || !td) return fallback || key || "";
  const msgKey = `club.situation.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback || key;
}

export function localizeShotSituation(raw, td) {
  if (!raw || raw === "—") return raw || "—";
  const key = FRENCH_SITUATION_TO_KEY[raw] || (raw in FRENCH_SITUATION_TO_KEY ? raw : null);
  return key ? localizeSituationKey(key, td, raw) : raw;
}

export function localizePartOf(matches, total, td) {
  if (!(matches > 0 && matches < total)) return null;
  if (!td) return `${matches} des ${total} matchs`;
  return td("club.partOfMatches", { part: matches, total });
}

export function formatClubMetric(metric, value, locale = "fr-FR", { total = false } = {}) {
  if (!metric || value == null || Number.isNaN(value)) return "—";
  const digits = total ? 0 : metric.digits;
  const text = normalizeSpaces(
    Number(value).toLocaleString(locale, {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    }),
  );
  const sign = metric.signed && value > 0 ? "+" : "";
  if (!metric.unit) return `${sign}${text}`;
  const sep = locale.startsWith("fr") || metric.unit !== "%" ? " " : "";
  return `${sign}${text}${sep}${metric.unit}`;
}

export function formatEuros(value, locale = "fr-FR", td) {
  if (value == null || Number.isNaN(value)) return "—";
  const fmt = (n, digits) =>
    normalizeSpaces(
      Number(n).toLocaleString(locale, {
        minimumFractionDigits: digits,
        maximumFractionDigits: digits,
      }),
    );
  if (value >= 1e9) {
    const num = fmt(value / 1e9, 2);
    return td ? td("club.eurBillion", { value: num }) : `${num} Md€`;
  }
  if (value >= 1e6) {
    const num = fmt(value / 1e6, value >= 1e8 ? 0 : 1);
    return td ? td("club.eurMillion", { value: num }) : `${num} M€`;
  }
  const num = fmt(value / 1e3, 0);
  return td ? td("club.eurThousand", { value: num }) : `${num} k€`;
}

/* --------------------------------------------------------- Absence helpers */

const ABSENCE_EXACT_KEYS = Object.freeze({
  "unknown injury": "absence.reason.unknownInjury",
  injury: "absence.reason.injury",
  "muscle injury": "absence.reason.muscleInjury",
  "muscular problems": "absence.reason.muscleProblems",
  "muscle problems": "absence.reason.muscleProblems",
  "muscle stiffness": "absence.reason.muscleStiffness",
  "muscle fatigue": "absence.reason.muscleFatigue",
  "sore muscles": "absence.reason.soreMuscles",
  "muscle strain": "absence.reason.strain",
  "pulled muscle": "absence.reason.strain",
  strain: "absence.reason.strain",
  "torn muscle fiber": "absence.reason.muscleTear",
  "torn muscle fibre": "absence.reason.muscleTear",
  "muscle fiber tear": "absence.reason.muscleTear",
  "muscle tear": "absence.reason.muscleTear",
  "torn muscle": "absence.reason.muscleTear",
  "partial muscle tear": "absence.reason.partialMuscleTear",
  "torn muscle bundle": "absence.reason.muscleBundleTear",
  "hairline fracture in the muscles": "absence.reason.microTear",
  "hairline crack in the muscle": "absence.reason.microTear",
  knock: "absence.reason.knock",
  "minor knock": "absence.reason.minorKnock",
  bruise: "absence.reason.contusion",
  contusion: "absence.reason.contusion",
  ill: "absence.reason.ill",
  illness: "absence.reason.illness",
  flu: "absence.reason.flu",
  "stomach flu": "absence.reason.stomachFlu",
  "gastrointestinal problems": "absence.reason.giProblems",
  cold: "absence.reason.cold",
  fever: "absence.reason.fever",
  infection: "absence.reason.infection",
  "virus infection": "absence.reason.viralInfection",
  virus: "absence.reason.viralInfection",
  quarantine: "absence.reason.quarantine",
  "food poisoning": "absence.reason.foodPoisoning",
  appendicitis: "absence.reason.appendicitis",
  fitness: "absence.reason.fitness",
  "lack of fitness": "absence.reason.fitness",
  "lack of match fitness": "absence.reason.fitness",
  rest: "absence.reason.rest",
  suspension: "absence.reason.suspension",
  "yellow card suspension": "absence.reason.yellowSusp",
  "red card suspension": "absence.reason.redSusp",
  "indirect card suspension": "absence.reason.indirectSusp",
  "personal reasons": "absence.reason.personal",
  concussion: "absence.reason.concussion",
  "cruciate ligament tear": "absence.reason.aclTear",
  "cruciate ligament rupture": "absence.reason.aclTear",
  "torn cruciate ligament": "absence.reason.aclTear",
  "cruciate ligament injury": "absence.reason.aclInjury",
  "cruciate ligament surgery": "absence.reason.aclSurgery",
  "partial damage to the cruciate ligament": "absence.reason.aclPartialInjury",
  "partial cruciate ligament tear": "absence.reason.aclPartialTear",
  "syndesmosis ligament tear": "absence.reason.syndesmosis",
  "syndesmotic ligament tear": "absence.reason.syndesmosis",
  "collateral ligament injury": "absence.reason.collateralInjury",
  "collateral ligament tear": "absence.reason.collateralTear",
  "torn ligament": "absence.reason.ligamentTear",
  "ligament injury": "absence.reason.ligamentInjury",
  "ligament tear": "absence.reason.ligamentTear",
  "torn ankle ligaments": "absence.reason.ankleLigTear",
  "ankle ligament tear": "absence.reason.ankleLigTear",
  "tendon rupture": "absence.reason.tendonRupture",
  "tendon irritation": "absence.reason.tendonIrritation",
  tendonitis: "absence.reason.tendonitis",
  tendinitis: "absence.reason.tendonitis",
  "patellar tendon problems": "absence.reason.patellarTendon",
  "meniscus tear": "absence.reason.meniscusTear",
  "torn meniscus": "absence.reason.meniscusTear",
  "tear of the lateral meniscus": "absence.reason.lateralMeniscus",
  "tear of the medial meniscus": "absence.reason.medialMeniscus",
  "meniscus injury": "absence.reason.meniscusInjury",
  "meniscus irritation": "absence.reason.meniscusIrritation",
  "bone edema": "absence.reason.boneEdema",
  "bone bruise": "absence.reason.boneEdema",
  "edema in the knee": "absence.reason.kneeEdema",
  "bone inflammation": "absence.reason.boneInflamm",
  "inflammation of pubic bone": "absence.reason.pubalgia",
  "pubic bone irritation": "absence.reason.pubalgia",
  pubalgia: "absence.reason.pubalgia",
  "inflammation of ligaments in the knee": "absence.reason.kneeLigInflamm",
  "tibial head contusion": "absence.reason.tibialContusion",
  "lung contusion": "absence.reason.lungContusion",
  "dental surgery": "absence.reason.dentalSurgery",
  surgery: "absence.reason.surgery",
  "stress fracture": "absence.reason.stressFracture",
  fracture: "absence.reason.fracture",
  hernia: "absence.reason.hernia",
  "inguinal hernia": "absence.reason.inguinalHernia",
  "herniated disc": "absence.reason.herniatedDisc",
  "sports hernia": "absence.reason.pubalgia",
  "abdominal muscle strain": "absence.reason.abdominalStrain",
  "abdominal strain": "absence.reason.abdominalStrain",
});

const ABSENCE_PARTS = [
  [["hamstring", "hamstrings"], "hamstring"],
  [["knee", "knee joint"], "knee"],
  [["ankle", "ankle joint"], "ankle"],
  [["calf", "calf muscle"], "calf"],
  [["thigh", "thigh muscle"], "thigh"],
  [["groin"], "groin"],
  [["adductor", "adductors"], "adductor"],
  [["shoulder"], "shoulder"],
  [["lower back"], "lowerBack"],
  [["back"], "back"],
  [["foot"], "foot"],
  [["hip"], "hip"],
  [["toe", "big toe"], "toe"],
  [["hand"], "hand"],
  [["wrist"], "wrist"],
  [["finger"], "finger"],
  [["thumb"], "thumb"],
  [["elbow"], "elbow"],
  [["heel"], "heel"],
  [["head"], "head"],
  [["face"], "face"],
  [["nose"], "nose"],
  [["eye"], "eye"],
  [["jaw"], "jaw"],
  [["neck"], "neck"],
  [["rib", "ribs"], "rib"],
  [["achilles tendon", "achilles"], "achilles"],
  [["abdominal", "abdominal muscles", "abdominal muscle", "abdomen"], "abdominal"],
  [["pelvis", "pelvic"], "pelvis"],
  [["leg", "lower leg"], "leg"],
  [["arm", "forearm"], "arm"],
  [["spine"], "spine"],
  [["collarbone", "clavicle"], "collarbone"],
  [["cheekbone"], "cheekbone"],
  [["metatarsal", "metatarsus"], "metatarsal"],
  [["tibia", "shin"], "tibia"],
  [["fibula"], "fibula"],
  [["meniscus"], "meniscus"],
  [["kneecap", "patella"], "patella"],
  [["chest"], "chest"],
  [["skull"], "skull"],
];
const ABSENCE_PART_MAP = new Map(
  ABSENCE_PARTS.flatMap(([names, id]) => names.map((name) => [name, id])),
);
const ABSENCE_PART_RE = [...ABSENCE_PART_MAP.keys()]
  .sort((a, b) => b.length - a.length)
  .map((name) => name.replace(/ /g, "\\s+"))
  .join("|");
const ABSENCE_HARM_RULES = [
  [`^(${ABSENCE_PART_RE}) injury$`, "injury"],
  [`^injury (?:to|of) (?:the )?(${ABSENCE_PART_RE})$`, "injury"],
  [`^(${ABSENCE_PART_RE}) (?:problems|problem|pain|complaint|complaints)$`, "pain"],
  [`^(${ABSENCE_PART_RE}) (?:surgery|operation)$`, "surgery"],
  [`^surgery (?:on|to) (?:the )?(${ABSENCE_PART_RE})$`, "surgery"],
  [`^(?:broken|fractured) (${ABSENCE_PART_RE})$`, "fracture"],
  [`^(${ABSENCE_PART_RE}) (?:fracture|break)$`, "fracture"],
  [`^(?:bruised|contused) (${ABSENCE_PART_RE})$`, "contusion"],
  [`^(${ABSENCE_PART_RE}) (?:bruise|contusion|bruising)$`, "contusion"],
  [`^(?:bruise|contusion) (?:on|of|to) (?:the )?(${ABSENCE_PART_RE})$`, "contusion"],
  [`^torn (${ABSENCE_PART_RE})(?: muscle)?$`, "tear"],
  [`^(${ABSENCE_PART_RE})(?: muscle)? (?:tear|rupture)$`, "tear"],
  [`^(${ABSENCE_PART_RE}) (?:strain|pull|strained)$`, "strain"],
  [`^(?:strained|pulled) (${ABSENCE_PART_RE})(?: muscle)?$`, "strain"],
  [`^(${ABSENCE_PART_RE}) sprain$`, "sprain"],
  [`^sprained (${ABSENCE_PART_RE})$`, "sprain"],
  [`^inflammation (?:in|of) (?:the )?(${ABSENCE_PART_RE})$`, "inflammation"],
  [`^(${ABSENCE_PART_RE}) inflammation$`, "inflammation"],
  [`^(${ABSENCE_PART_RE}) irritation$`, "irritation"],
  [`^(${ABSENCE_PART_RE}) edema$`, "edema"],
  [`^edema (?:in|of) (?:the )?(${ABSENCE_PART_RE})$`, "edema"],
].map(([pattern, harm]) => [new RegExp(pattern), harm]);

export function localizeAbsenceReason(absence, td, lang = DEFAULT_LANGUAGE, fallbackFr = null) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === "fr" || !td) return fallbackFr;
  const key = String(absence?.label || "").trim().toLowerCase().replace(/\s+/g, " ");
  if (key === "corona virus" || key === "coronavirus" || key === "covid-19") return "Covid-19";
  if (ABSENCE_EXACT_KEYS[key]) return td(ABSENCE_EXACT_KEYS[key]);
  for (const [regex, harm] of ABSENCE_HARM_RULES) {
    const m = key.match(regex);
    if (m) {
      const partId = ABSENCE_PART_MAP.get(m[1].replace(/\s+/g, " "));
      if (partId) return td(`absence.harm.${harm}`, { part: td(`absence.part.${partId}`) });
    }
  }
  const kind = absence?.kind;
  if (kind === "illness") return td("absence.reason.illness");
  if (kind === "suspension") return td("absence.reason.suspension");
  if (kind === "injury") return td("absence.reason.injury");
  return td("absence.reason.unknown");
}

const DAY_MS = 86_400_000;
const parseUtcDay = (iso) => Date.parse(`${String(iso || "").slice(0, 10)}T00:00:00Z`);
const isKnownDay = (iso) => Boolean(iso) && Number.isFinite(parseUtcDay(iso));

export function localizeAbsenceDate(iso, asOf, locale = "fr-FR") {
  if (!isKnownDay(iso)) return null;
  const sameYear = Boolean(asOf && String(asOf).slice(0, 4) === String(iso).slice(0, 4));
  return formatLocalizedDate(
    new Date(parseUtcDay(iso)),
    locale,
    sameYear
      ? { day: "numeric", month: "short", timeZone: "UTC" }
      : { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" },
  );
}

export function localizeReturnDistance(iso, asOf, td) {
  if (!isKnownDay(iso) || !isKnownDay(asOf)) return null;
  const days = Math.round((parseUtcDay(iso) - parseUtcDay(asOf)) / DAY_MS);
  if (days < 0) return null;
  if (days === 0) return td ? td("absence.today") : "aujourd’hui";
  if (days < 14) return td ? td("absence.inDays", { count: days }) : `dans ${days} j`;
  const weeks = Math.round(days / 7);
  return td ? td("absence.inWeeks", { count: weeks }) : `dans ${weeks} sem.`;
}

export function localizeAbsenceScale(rows, asOf, locale = "fr-FR") {
  const start = parseUtcDay(isKnownDay(asOf) ? asOf : new Date().toISOString().slice(0, 10));
  const latest = Math.max(
    start + 42 * DAY_MS,
    ...(rows || []).filter((a) => isKnownDay(a.expectedReturn)).map((a) => parseUtcDay(a.expectedReturn)),
  );
  const last = new Date(latest);
  let end = Date.UTC(last.getUTCFullYear(), last.getUTCMonth() + 1, 1);
  const cap = new Date(start);
  end = Math.min(end, Date.UTC(cap.getUTCFullYear(), cap.getUTCMonth() + 9, 1));
  const span = end - start;
  const ticks = [];
  for (let d = new Date(start); ; ) {
    const next = Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1);
    if (next >= end) break;
    ticks.push({
      at: (next - start) / span,
      label: formatLocalizedDate(new Date(next), locale, { month: "short", timeZone: "UTC" }),
    });
    d = new Date(next);
  }
  return {
    ticks,
    at: (iso) => Math.max(0, Math.min(1, (parseUtcDay(iso) - start) / span)),
    beyond: (iso) => parseUtcDay(iso) > end,
  };
}

export function localizeAbsenceTitle(absence, asOf, td, lang, locale, fallbackReason) {
  const reason = localizeAbsenceReason(absence, td, lang, fallbackReason) || fallbackReason || "";
  if (absence?.kind === "suspension") {
    const n = absence.matchesRemaining;
    const comp = absence?.competition?.name || absence?.competition?.code || null;
    const where = comp ? td("absence.titleSuspInComp", { competition: comp }) : "";
    return n
      ? td(pluralKey("absence.titleSuspRemaining", n), { reason, count: n, where })
      : `${reason}${where}`;
  }
  return absence?.expectedReturn
    ? td("absence.titleReturnExpected", {
        reason,
        date: localizeAbsenceDate(absence.expectedReturn, asOf, locale) || "",
      })
    : td("absence.titleReturnUnknown", { reason });
}

/* --------------------------------------------------------- Stadium helpers */

const STADIUM_PLAN_TITLES = Object.freeze({
  "Plan des tribunes": "stadium.planAlt",
  "Plans des tribunes": "stadium.plan.plansTitle",
  "Informations sur le stade": "stadium.plan.infoTitle",
  "Plan interactif et vue 3D": "stadium.plan.interactive3d",
  "Plan interactif des accès": "stadium.plan.interactiveAccess",
});

const STADIUM_PLAN_FORMATS = Object.freeze({
  Plan: "stadium.plan.formatMap",
  Plans: "stadium.plan.formatMaps",
});

export function localizeStadiumPlan(plan, td) {
  if (!plan || !td) return plan;
  return {
    ...plan,
    title: STADIUM_PLAN_TITLES[plan.title] ? td(STADIUM_PLAN_TITLES[plan.title]) : plan.title,
    format: STADIUM_PLAN_FORMATS[plan.format] ? td(STADIUM_PLAN_FORMATS[plan.format]) : plan.format,
  };
}

/* ---------------------------------------------------------- Nation helpers */

const NATION_COMP_PREFIXES = [
  ["Ligue des nations", "nation.comp.nationsLeague"],
  ["Coupe du monde", "nation.comp.worldCup"],
  ["Matchs amicaux", "nation.comp.friendlies"],
  ["Match amical", "nation.comp.friendly"],
  ["Qualifications", "nation.comp.qualifiers"],
  ["Copa América", "nation.comp.copaAmerica"],
  ["CAN", "nation.comp.afcon"],
  ["Euro", "nation.comp.euro"],
];

export function localizeNationCompetition(raw, td) {
  const s = String(raw || "").trim();
  if (!s || !td) return s;
  for (const [prefix, key] of NATION_COMP_PREFIXES) {
    if (s === prefix) return td(key);
    if (s.startsWith(`${prefix} `)) {
      return `${td(key)}${s.slice(prefix.length)}`;
    }
  }
  return s;
}

const RUN_STAGE_TD_KEYS = Object.freeze({
  "1er tour": "nation.stage.firstRound",
  "16es": "comp.round.r32Short",
  "8es": "comp.round.r16Short",
  Quarts: "comp.round.qfShort",
  Demi: "nation.stage.semiShort",
  "Poule finale": "comp.round.finalPool",
  "Match 3e place": "nation.stage.thirdPlaceMatch",
  Finale: "comp.round.final",
  Finaliste: "nation.stage.runnerUp",
  Vainqueur: "comp.round.winner",
  "Phase non renseignée": "nation.stage.unknown",
});

export function localizeRunStage(stage, td, lang = DEFAULT_LANGUAGE) {
  if (!stage) return "";
  if (stage === "2e") return formatOrdinal(2, lang);
  if (stage === "3e") return formatOrdinal(3, lang);
  if (stage === "4e") return formatOrdinal(4, lang);
  if (RUN_STAGE_TD_KEYS[stage] && td) return td(RUN_STAGE_TD_KEYS[stage]);
  return stage;
}
