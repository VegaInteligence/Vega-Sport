// Client-side on-demand detail dictionary loader, interpolator & render-time helpers (#111 / VI-62).
// Fetches /i18n/details/<lang>.json on language switch (0 bytes in client JS chunks for non-FR locales).
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import { formatOrdinal, pluralKey } from "./engine.js";
import { localizeCountry } from "./countries.js";
import { localizeMetricLabel, localizePositionBucket } from "./domain.js";
import { matchGradeForDisplay } from "../services/grades.js";
import detailsFr from "./details-fr.js";
import {
  loadDetails as loadRegisteredDetails,
  registerFallbackDetails,
  seedDetails as seedRegisteredDetails,
} from "./details-registry.js";

registerFallbackDetails(detailsFr);

export function seedDetails(lang, data) {
  return seedRegisteredDetails(lang, data);
}

export async function loadDetails(lang) {
  return loadRegisteredDetails(lang);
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

const numberFormatCache = new Map();
function getNumberFormatter(locale, minDigits, maxDigits = minDigits) {
  const key = `${locale}:${minDigits}:${maxDigits}`;
  let fmt = numberFormatCache.get(key);
  if (!fmt) {
    fmt = new Intl.NumberFormat(locale, {
      minimumFractionDigits: minDigits,
      maximumFractionDigits: maxDigits,
    });
    numberFormatCache.set(key, fmt);
  }
  return fmt;
}

export function formatNumberCached(value, locale = "fr-FR", minDigits = 0, maxDigits = minDigits) {
  return normalizeSpaces(getNumberFormatter(locale, minDigits, maxDigits).format(Number(value)));
}

const dateFormatCache = new Map();
function getDateFormatter(locale, options) {
  const key = `${locale}|${options?.year ?? ""}|${options?.month ?? ""}|${options?.day ?? ""}|${options?.weekday ?? ""}|${options?.hour ?? ""}|${options?.minute ?? ""}|${options?.timeZone ?? ""}`;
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
  "Note /10": "common.matchGrade",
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
    case "Interrompu":
      return t ? t("calendar.suspended") : raw;
    case "Penalties":
    case "penalties":
    case "Tirs au but":
      return td ? td("match.shootoutTitle") : raw;
    default:
      return raw;
  }
}

const EXACT_STAGE_TD_KEYS = Object.freeze({
  Qualifying: "nation.comp.qualifiers",
  Qualifications: "nation.comp.qualifiers",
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
    "Reporté": t("calendar.postponed"),
    "Annulé": t("calendar.canceled"),
    "Forfait": t("calendar.awarded"),
    "Interrompu": t("calendar.suspended"),
    "Terminé": t("common.finished"),
    "Mi-temps": td("match.live.halfTime"),
    "En direct · Tirs au but": td("match.live.liveShootout"),
    "En direct": t("common.live"),
    "Fil en pause": td("match.live.feedPaused"),
  };
  const clockMap = {
    Terminé: t("common.finished"),
    Arrêté: td("match.live.abandoned"),
    "Reporté": t("calendar.postponed"),
    "Annulé": t("calendar.canceled"),
    "Forfait": t("calendar.awarded"),
    "Interrompu": t("calendar.suspended"),
    "Mi-temps": td("match.live.halfTime"),
    "Tirs au but": td("match.shootoutTitle"),
    "En direct": t("common.live"),
  };
  let label = labelMap[status.label] || status.label;
  if (/^En direct · /.test(status.label) && !labelMap[status.label]) {
    label = td("match.live.liveClock", { clock: status.label.replace(/^En direct · /, "") });
  } else if (/^Interrompu · /.test(status.label) && !labelMap[status.label]) {
    label = `${t("calendar.suspended")} · ${status.label.replace(/^Interrompu · /, "")}`;
  } else if (/^Fil en pause · /.test(status.label) && !labelMap[status.label]) {
    label = td("match.live.feedPausedClock", { clock: status.label.replace(/^Fil en pause · /, "") });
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
    case "Reporté":
      return t("calendar.postponed");
    case "Annulé":
      return t("calendar.canceled");
    case "Forfait":
      return t("calendar.awarded");
    case "Interrompu":
      return t("calendar.suspended");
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
  const text = formatNumberCached(value, locale, digits, digits);
  const sign = metric.signed && value > 0 ? "+" : "";
  if (!metric.unit) return `${sign}${text}`;
  const sep = locale.startsWith("fr") || metric.unit !== "%" ? " " : "";
  return `${sign}${text}${sep}${metric.unit}`;
}

export function formatEuros(value, locale = "fr-FR", td) {
  if (value == null || Number.isNaN(value)) return "—";
  const fmt = (n, digits) => formatNumberCached(n, locale, digits, digits);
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

/* --------------------------------------------------- Player Detail helpers */

export function formatLocalizedNumber(value, decimals = 0, locale = "fr-FR", { signed = false, unit = "" } = {}) {
  if (value == null || Number.isNaN(Number(value))) return "—";
  const num = Number(value);
  const text = formatNumberCached(num, locale, decimals, decimals);
  const sign = signed && num > 0 ? "+" : "";
  if (!unit) return `${sign}${text}`;
  const cleanUnit = unit.trim();
  const sep = cleanUnit === "%" && !locale.startsWith("fr") ? "" : " ";
  return `${sign}${text}${sep}${cleanUnit}`;
}

export function formatShortIsoDate(iso, locale = "fr-FR") {
  if (!iso) return "—";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  if (!m) return String(iso);
  return formatLocalizedDate(
    new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])),
    locale,
    { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" },
  );
}

export function formatDayMonthIso(iso, locale = "fr-FR") {
  if (!iso) return "";
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
  if (!m) return String(iso);
  return formatLocalizedDate(
    new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])),
    locale,
    { day: "2-digit", month: "2-digit", timeZone: "UTC" },
  );
}

export function formatMonthShort(monthIndex, locale = "fr-FR") {
  return formatLocalizedDate(new Date(Date.UTC(2025, monthIndex, 1)), locale, {
    month: "short",
    timeZone: "UTC",
  });
}

const PEER_GROUP_KEYS = Object.freeze({
  G: "player.peers.G",
  D: "player.peers.D",
  M: "player.peers.M",
  O: "player.peers.O",
  F: "player.peers.F",
  gardiens: "player.peers.G",
  défenseurs: "player.peers.D",
  milieux: "player.peers.M",
  "milieux offensifs et attaquants": "player.peers.O",
  "joueurs de champ": "player.peers.F",
  "joueurs du même poste": "player.peers.default",
  "joueurs du poste": "player.peers.default",
});

export function localizePeerGroup(roleOrPeers, td) {
  if (!td) return typeof roleOrPeers === "string" ? roleOrPeers : roleOrPeers?.peers || "joueurs du même poste";
  const raw = typeof roleOrPeers === "string" ? roleOrPeers : roleOrPeers?.group || roleOrPeers?.peers;
  const key = PEER_GROUP_KEYS[raw] || PEER_GROUP_KEYS[String(raw || "").trim().toLowerCase()];
  return key ? td(key) : td("player.peers.default");
}

const POS_CODE_KEYS = Object.freeze({
  G: "player.posCode.G",
  GAR: "player.posCode.G",
  Gardien: "player.posCode.G",
  D: "player.posCode.D",
  DÉF: "player.posCode.D",
  Défenseur: "player.posCode.D",
  M: "player.posCode.M",
  MIL: "player.posCode.M",
  Milieu: "player.posCode.M",
  AM: "player.posCode.AM",
  MO: "player.posCode.AM",
  "Milieu offensif": "player.posCode.AM",
  A: "player.posCode.A",
  ATT: "player.posCode.A",
  Attaquant: "player.posCode.A",
});

export function localizePositionCode(codeOrLabel, td) {
  if (!codeOrLabel || !td) return codeOrLabel || "";
  const key = POS_CODE_KEYS[codeOrLabel];
  return key ? td(key) : codeOrLabel;
}

const ROLE_PROFILE_KEYS = Object.freeze({
  recovery: "player.role.recovery",
  Récupération: "player.role.recovery",
  defending: "player.role.defending",
  "Défense de surface": "player.role.defending",
  build: "player.role.build",
  Construction: "player.role.build",
  creation: "player.role.creation",
  Création: "player.role.creation",
  dribbling: "player.role.dribbling",
  Percussion: "player.role.dribbling",
  finishing: "player.role.finishing",
  "Présence offensive": "player.role.finishing",
  shotstopper: "player.role.shotstopper",
  Arrêts: "player.role.shotstopper",
});

export function localizeRoleProfile(idOrLabel, td, fallback) {
  if (!td) return fallback || idOrLabel || "";
  const key = ROLE_PROFILE_KEYS[idOrLabel];
  return key ? td(key) : fallback || idOrLabel || "";
}

const PLAYER_FAMILY_KEYS = Object.freeze({
  keeper: "player.family.keeper",
  Gardien: "player.family.keeper",
  finishing: "player.family.finishing",
  Finition: "player.family.finishing",
  creation: "player.family.creation",
  Création: "player.family.creation",
  progression: "player.family.progression",
  Progression: "player.family.progression",
  passing: "player.family.passing",
  Passe: "player.family.passing",
  "Jeu de passes": "player.family.passingFull",
  defending: "player.family.defending",
  Défense: "player.family.defending",
  defence: "player.family.defence",
  "Défense & duels": "player.family.defence",
  "Défense et duels": "player.family.defence",
  security: "player.family.security",
  "Sécurité de balle": "player.family.security",
});

export function localizePlayerFamily(idOrTitle, td, fallback) {
  if (!td) return fallback || idOrTitle || "";
  const key = PLAYER_FAMILY_KEYS[idOrTitle];
  return key ? td(key) : fallback || idOrTitle || "";
}

const METRIC_SHORT_TD_KEYS = Object.freeze({
  xg: "player.metricShort.xg",
  xa: "player.metricShort.xa",
  bigChancesCreated: "player.metricShort.bigChancesCreated",
  passesFinalThird: "player.metricShort.passesFinalThird",
  duelRate: "player.metricShort.duelRate",
  touchesBox: "player.metricShort.touchesBox",
});

export function localizePlayerMetricShort(key, t, td, fallback) {
  if (METRIC_SHORT_TD_KEYS[key] && td) return td(METRIC_SHORT_TD_KEYS[key]);
  return t ? localizeMetricLabel(key, t, fallback) : fallback || key;
}

export function localizePlayerStyleTag(key, td, fallback) {
  if (!key || !td) return fallback || "";
  const msgKey = `player.styleTag.${key}`;
  const value = td(msgKey);
  return value && value !== msgKey ? value : fallback || "";
}

const FOOT_TD_KEYS = Object.freeze({
  left: "player.bio.footLeft",
  gauche: "player.bio.footLeft",
  right: "player.bio.footRight",
  droit: "player.bio.footRight",
  both: "player.bio.footBoth",
  "les deux": "player.bio.footBoth",
});

const BIO_LABEL_KEYS = Object.freeze({
  Âge: "player.bio.age",
  Taille: "player.bio.height",
  "Pied fort": "player.bio.foot",
  Nationalité: "player.bio.nationality",
  "Fin de contrat": "player.bio.contract",
  Poste: "player.bio.position",
  Agent: "player.bio.agent",
  Sélection: "player.bio.selection",
  "Temps de jeu": "player.bio.playingTime",
});

function parseFrenchDmy(raw) {
  const m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(String(raw || "").trim());
  return m ? `${m[3]}-${m[2]}-${m[1]}` : null;
}

export function localizeBioFact(item, td, t, lang = DEFAULT_LANGUAGE, locale = "fr-FR") {
  if (!item || !td) return item;
  const termLabel = item.termLabel || item.label;
  const displayLabel = BIO_LABEL_KEYS[termLabel] ? td(BIO_LABEL_KEYS[termLabel]) : item.label;
  let displayValue = item.value;
  let displayNote = item.note;

  if (termLabel === "Âge") {
    const m = /^(\d+)\s+ans$/i.exec(String(item.value || "").trim());
    if (m) displayValue = td("player.bio.ageYears", { age: m[1] });
    const iso = parseFrenchDmy(item.note);
    if (iso) displayNote = formatShortIsoDate(iso, locale);
  } else if (termLabel === "Taille") {
    const m = /^(\d+)[,.](\d+)\s*m$/i.exec(String(item.value || "").trim());
    if (m) {
      const meters = Number(`${m[1]}.${m[2]}`);
      displayValue = `${formatLocalizedNumber(meters, 2, locale)} ${lang === "ru" ? "м" : "m"}`;
    }
  } else if (termLabel === "Pied fort") {
    const footKey = FOOT_TD_KEYS[String(item.value || "").trim().toLowerCase()];
    if (footKey) displayValue = td(footKey);
  } else if (termLabel === "Nationalité") {
    displayValue = localizeCountry(item.value, lang);
  } else if (termLabel === "Poste" && t) {
    displayValue = localizePositionBucket(item.value, t);
  } else if (termLabel === "Fin de contrat") {
    const isoVal = parseFrenchDmy(item.value);
    if (isoVal) {
      displayValue = formatShortIsoDate(isoVal, locale);
    } else {
      const seasonM = /^Saison\s+(.+)\s+(\d{4})$/.exec(String(item.value || "").trim());
      if (seasonM) {
        displayValue = td("player.bio.contractSeason", {
          competition: seasonM[1],
          season: seasonM[2],
        });
      }
    }
    if (typeof displayNote === "string") {
      const obsM = /^(.+?)\s*·\s*Relevé du\s+(\d{2}\/\d{2}\/\d{4})$/.exec(displayNote);
      if (obsM) {
        const obsIso = parseFrenchDmy(obsM[2]);
        displayNote = td("player.bio.contractObserved", {
          club: obsM[1],
          date: obsIso ? formatShortIsoDate(obsIso, locale) : obsM[2],
        });
      }
    }
  }

  return { ...item, termLabel, displayLabel, displayValue, displayNote };
}

export function localizeContractSummary(contract, td, locale = "fr-FR") {
  if (!contract?.summary || !td) return contract?.summary || "—";
  const parts = String(contract.summary).split(" · ");
  const out = parts.map((part) => {
    const iso = parseFrenchDmy(part);
    if (iso) return formatShortIsoDate(iso, locale);
    const seasonM = /^Saison\s+(.+)\s+(\d{4})$/.exec(part.trim());
    if (seasonM) {
      return td("player.bio.contractSeason", {
        competition: seasonM[1],
        season: seasonM[2],
      });
    }
    const obsM = /^Relevé du\s+(\d{2}\/\d{2}\/\d{4})$/.exec(part.trim());
    if (obsM) {
      const obsIso = parseFrenchDmy(obsM[1]);
      return td("player.bio.contractObserved", {
        club: "",
        date: obsIso ? formatShortIsoDate(obsIso, locale) : obsM[1],
      }).replace(/^\s*·\s*/, "");
    }
    return part;
  });
  return out.join(" · ");
}

const HONOUR_GROUP_KEYS = Object.freeze({
  "distinctions individuelles": "player.honours.group.individual",
  "en sélection": "player.honours.group.international",
  sélection: "player.honours.group.international",
  "en club": "player.honours.group.club",
  club: "player.honours.group.club",
  "coupes d’europe": "player.honours.group.europe",
  "coupes d'europe": "player.honours.group.europe",
});

export function localizeHonourGroup(group, td) {
  if (!group || !td) return group || "";
  const key = HONOUR_GROUP_KEYS[String(group).trim().toLowerCase()];
  return key ? td(key) : group;
}

const PARTICIPATION_STATUS_KEYS = Object.freeze({
  played: "player.status.played",
  bench: "player.status.bench",
  absent: "player.status.absent",
  present_zero: "player.status.present_zero",
  substitute_unknown: "player.status.substitute_unknown",
  minutes_unknown: "player.status.minutes_unknown",
  participation_unknown: "player.status.participation_unknown",
  upcoming: "player.status.upcoming",
});

export function localizeParticipationStatus(status, td, fallback) {
  if (!status || !td) return fallback || status || "";
  const key = PARTICIPATION_STATUS_KEYS[status];
  return key ? td(key) : fallback || status;
}

const SHOT_OUTCOME_KEYS = Object.freeze({
  But: "player.chart.shotGoal",
  "Cadré sans but": "player.shots.outcomeTarget",
  "Non cadré": "player.shots.outcomeMiss",
  Bloqué: "player.shots.outcomeBlocked",
  Poteau: "player.shots.outcomePost",
  "Contre son camp": "player.shots.filterOwn",
  "Résultat inconnu": "player.shots.filterUnknown",
});

export function localizeShotOutcome(outcome, td) {
  if (!outcome || !td) return outcome || "";
  const key = SHOT_OUTCOME_KEYS[outcome];
  return key ? td(key) : outcome;
}

export function formatMarketAmount(euros, locale = "fr-FR", td) {
  if (typeof euros !== "number" || !Number.isFinite(euros) || euros < 0) return "—";
  if (euros < 1e3) {
    return `${formatLocalizedNumber(euros, 0, locale)} €`;
  }
  return formatEuros(euros, locale, td);
}

export function localizeMarketValuation(history, record, locale = "fr-FR", td) {
  const latest = history?.at(-1);
  if (latest && Number.isFinite(latest.valueEur)) {
    return {
      amount: formatMarketAmount(latest.valueEur, locale, td),
      updated: latest.date ? formatShortIsoDate(latest.date, locale) : null,
    };
  }
  const rawVal = record?.market_value_eur ?? record?.market_value;
  if (typeof rawVal === "number" && Number.isFinite(rawVal) && rawVal >= 0) {
    const updatedIso = typeof record?.market_value_updated_at === "string"
      ? record.market_value_updated_at.slice(0, 10)
      : null;
    return {
      amount: formatMarketAmount(rawVal, locale, td),
      updated: updatedIso && /^\d{4}-\d{2}-\d{2}$/.test(updatedIso) ? formatShortIsoDate(updatedIso, locale) : null,
    };
  }
  return null;
}

const TRANSFER_KIND_KEYS = Object.freeze({
  transfer: "player.transfer.transfer",
  free: "player.transfer.free",
  loan: "player.transfer.loan",
  loan_return: "player.transfer.loan_return",
  internal: "player.transfer.internal",
  estimate: "player.transfer.estimate",
});

const TRANSFER_NOTE_KEYS = Object.freeze({
  free: "player.transfer.freeShort",
  loan: "player.transfer.loan",
  loan_return: "player.transfer.loan_return",
  internal: "player.transfer.internal",
});

export function localizeTransferTip(move, td, locale = "fr-FR") {
  const kindLabel = TRANSFER_KIND_KEYS[move.kind]
    ? td(TRANSFER_KIND_KEYS[move.kind])
    : td("player.transfer.arrival");
  return {
    title: move.from ? `${move.from.name} → ${move.club.name}` : move.club.name,
    rows: [
      [kindLabel, formatShortIsoDate(move.date, locale)],
      ...(move.feeEur ? [[td("player.transfer.fee"), formatMarketAmount(move.feeEur, locale, td)]] : []),
    ],
  };
}

export function localizeTransferNote(move, td, locale = "fr-FR") {
  const detail = move.feeEur
    ? formatMarketAmount(move.feeEur, locale, td)
    : TRANSFER_NOTE_KEYS[move.kind]
      ? td(TRANSFER_NOTE_KEYS[move.kind])
      : null;
  const datePart = move.date
    ? formatLocalizedDate(new Date(`${String(move.date).slice(0, 10)}T00:00:00Z`), locale, {
        month: "short",
        year: "numeric",
        timeZone: "UTC",
      })
    : null;
  return [datePart, detail].filter(Boolean).join(" · ");
}

export function localizeVegaParts(power, td, locale = "fr-FR") {
  const own = power?.own ?? power?.ownContribution;
  const club = power?.club ?? power?.clubLevel;
  if (!Number.isFinite(own) || !Number.isFinite(club) || !td) return null;
  return td("player.vega.parts", {
    own: formatLocalizedNumber(own, 1, locale),
    club: formatLocalizedNumber(club, 1, locale),
  });
}

export function localizeBreakoutSignal(breakout, td, locale = "fr-FR") {
  if (!Number.isFinite(breakout?.percentile) || !Number.isFinite(breakout?.minutes) || !td) {
    return null;
  }
  const ahead = Math.min(99, Math.round(breakout.percentile));
  return td("player.vega.breakout", {
    minutes: formatLocalizedNumber(breakout.minutes, 0, locale),
    ahead,
  });
}

const THIRD_CELLS_SHARE = [1, 1, 1];
const shareList = (values) => {
  const sum = values.reduce((acc, v) => acc + v, 0);
  return sum ? values.map((v) => (100 * v) / sum) : values.map(() => null);
};
const dominantShare = (values) => {
  const ranked = values.map((share, index) => ({ share, index })).sort((a, b) => b.share - a.share);
  return ranked[0].share >= 45 && ranked[0].share - ranked[1].share >= 10 ? ranked[0].index : null;
};

export function localizeStyleReadings(styleValue, td, locale = "fr-FR") {
  if (!styleValue || !td) return { lines: [], passes: null };
  const lines = [];
  const zones = styleValue.zones;
  if (zones?.actions && zones.matches >= 5) {
    const thirds = shareList(zones.thirds);
    const sides = shareList(zones.sides);
    const third = dominantShare(shareList(thirds.map((sh, i) => sh / THIRD_CELLS_SHARE[i])));
    const side = dominantShare(sides);
    const where = [
      third == null ? null : td(`player.style.third${third}`),
      side == null ? null : td(`player.style.side${side}`),
    ].filter(Boolean);
    lines.push({
      key: "zones",
      title: where.length ? td("player.style.mostlyWhere", { where: where.join(", ") }) : td("player.style.spreadPresence"),
      text: td("player.style.zoneText", {
        finalThird: formatLocalizedNumber(thirds[2], 0, locale),
        right: formatLocalizedNumber(sides[0], 0, locale),
        left: formatLocalizedNumber(sides[2], 0, locale),
      }),
    });
  }
  const shots = styleValue.shots;
  if (shots && shots.shots >= 10) {
    const feet = shots.rightFoot + shots.leftFoot;
    const right = feet ? (100 * shots.rightFoot) / feet : null;
    const header = (100 * shots.header) / shots.shots;
    const footTitle =
      right == null
        ? td("player.style.footHeader")
        : right >= 70
          ? td("player.style.footRight")
          : 100 - right >= 70
            ? td("player.style.footLeft")
            : td("player.style.footBoth");
    const feetText =
      right == null
        ? null
        : right >= 50
          ? td("player.style.footRightFirst", {
              first: formatLocalizedNumber(right, 0, locale),
              second: formatLocalizedNumber(100 - right, 0, locale),
            })
          : td("player.style.footLeftFirst", {
              first: formatLocalizedNumber(100 - right, 0, locale),
              second: formatLocalizedNumber(right, 0, locale),
            });
    const parts = [
      feetText,
      td("player.style.headersPct", { pct: formatLocalizedNumber(header, 0, locale) }),
    ].filter(Boolean);
    lines.push({
      key: "foot",
      title: footTitle,
      text: td("player.style.nonPenShots", {
        text: parts.join(" · "),
        count: formatLocalizedNumber(shots.shots, 0, locale),
      }),
    });
    const inside = (100 * shots.insideBox) / shots.shots;
    lines.push({
      key: "box",
      title: inside >= 80 ? td("player.style.boxClose") : inside <= 50 ? td("player.style.boxFar") : td("player.style.boxMixed"),
      text: td("player.style.boxText", {
        pct: formatLocalizedNumber(inside, 0, locale),
        inside: formatLocalizedNumber(shots.insideBox, 0, locale),
        total: formatLocalizedNumber(shots.shots, 0, locale),
      }),
    });
  }
  const p = styleValue.passes;
  const passes = p
    ? {
        text: td("player.style.passText", { share: formatLocalizedNumber(p.share, 1, locale) }),
        rank:
          p.percentile == null
            ? null
            : p.percentile >= 50
              ? td("player.style.passMore", {
                  pct: formatLocalizedNumber(p.percentile, 0, locale),
                  cohort: localizePeerGroup(p.cohort?.label, td),
                  comp: p.competition,
                })
              : td("player.style.passLess", {
                  pct: formatLocalizedNumber(100 - p.percentile, 0, locale),
                  cohort: localizePeerGroup(p.cohort?.label, td),
                  comp: p.competition,
                }),
        note: td("player.style.passNote", { count: formatLocalizedNumber(p.networks, 0, locale) }),
      }
    : null;
  return { lines, passes };
}

const PHYSICAL_UNIT_KEYS = Object.freeze({
  distance: "player.phys.unit.km90",
  running: "player.phys.unit.m90",
  sprinting: "player.phys.unit.m90",
  sprints: "player.phys.unit.per90",
  topSpeed: "player.phys.unit.topSpeed",
});

export function localizePhysicalRow(key, td, fallback) {
  if (!key || !td) return fallback || { label: key, unit: "" };
  const label = td(`player.phys.row.${key}`);
  const unit = PHYSICAL_UNIT_KEYS[key] ? td(PHYSICAL_UNIT_KEYS[key]) : fallback?.unit || "";
  return { label: label !== `player.phys.row.${key}` ? label : fallback?.label || key, unit };
}

const SPEED_ZONE_KEYS = Object.freeze({
  Sprint: "player.phys.zoneSprint",
  Course: "player.phys.zoneRun",
  "Reste de la distance": "player.phys.zoneRest",
});

export function localizeSpeedZoneLabel(label, td) {
  if (!label || !td) return label || "";
  return SPEED_ZONE_KEYS[label] ? td(SPEED_ZONE_KEYS[label]) : label;
}

const RECENT_TILE_MAP = Object.freeze({
  Arrêts: { ns: "t", key: "metrics.saves" },
  "Buts encaissés": { ns: "t", key: "metrics.src.goalsConceded" },
  "Buts évités": { ns: "t", key: "metrics.goalsPrevented" },
  "Clean sheets": { ns: "td", key: "player.recent.tile.cleanSheets" },
  "Duels gagnés": { ns: "t", key: "metrics.duelsWon" },
  "Tacles + interc.": { ns: "td", key: "player.recent.tile.tacklesInt" },
  Dégagements: { ns: "t", key: "metrics.clearances" },
  "Passes réussies": { ns: "t", key: "metrics.passesAccurate" },
  "Occasions créées": { ns: "t", key: "metrics.chancesCreated" },
  Récupérations: { ns: "t", key: "metrics.recoveries" },
  "Buts · passes d.": { ns: "td", key: "player.recent.tile.goalsAssists" },
  Buts: { ns: "t", key: "metrics.goals" },
  "Passes d.": { ns: "td", key: "player.recent.tile.assistsShort" },
  "Tirs cadrés": { ns: "t", key: "metrics.shotsOnTarget" },
});

export function localizeRecentTileLabel(frLabel, td, t) {
  const entry = RECENT_TILE_MAP[frLabel];
  if (!entry) return frLabel;
  if (entry.ns === "t" && t) return t(entry.key);
  if (entry.ns === "td" && td) return td(entry.key);
  return frLabel;
}

export function localizeSwapLine(answer, td, t, locale = "fr-FR") {
  if (!answer?.out?.name || !answer.in?.name || !td) return null;
  const line = {
    key: answer.in.id,
    title: td("player.swap.lineTitle", { inName: answer.in.name, outName: answer.out.name }),
    club: answer.club?.name || null,
  };
  if (answer.reason === "goalkeeper") return { ...line, text: td("player.swap.reasonGk") };
  if (answer.reason === "role") {
    const inPos = (t ? localizePositionBucket(answer.inPosition, t) : answer.inPosition || "").toLowerCase();
    const outPos = (t ? localizePositionBucket(answer.position, t) : answer.position || "").toLowerCase();
    return {
      ...line,
      text: td("player.swap.reasonRole", {
        inName: answer.in.name,
        inPos,
        outName: answer.out.name,
        outPos,
      }),
    };
  }
  if (answer.reason === "minutes") return { ...line, text: td("player.swap.reasonMinutes") };
  const estimate = answer.estimate;
  const league = answer.club?.league;
  if (!estimate || !league || !Number.isFinite(estimate.pointsPerMatch)) return null;
  const fmtPts = (val, decimals) =>
    td(Math.abs(val) < 2 ? "player.swap.pts_one" : "player.swap.pts_other", {
      value: formatLocalizedNumber(val, decimals, locale, { signed: true }),
    });
  const season =
    league.matches >= 2 && Number.isFinite(estimate.pointsPerSeason)
      ? td("player.swap.seasonPart", {
          pts: fmtPts(estimate.pointsPerSeason, 1),
          matches: formatLocalizedNumber(league.matches, 0, locale),
        })
      : "";
  return {
    ...line,
    estimate: true,
    text: td("player.swap.estimateText", {
      pts: fmtPts(estimate.pointsPerMatch, 2),
      league: league.name,
      season,
    }),
    detail: td("player.swap.detail", {
      inRate: formatLocalizedNumber(answer.in.rate, 2, locale, { signed: true }),
      outRate: formatLocalizedNumber(answer.out.rate, 2, locale, { signed: true }),
      elo: formatLocalizedNumber(estimate.elo, 0, locale, { signed: true }),
      club: answer.club.name,
    }),
  };
}

export function localizeReturnSummary(answer, td, t, locale = "fr-FR") {
  const absence = answer?.absence;
  if (!absence?.days || !answer.matchesBack || !td) return null;
  const backDate = absence.returnedOn ? formatShortIsoDate(absence.returnedOn, locale) : null;
  const ranks = [td("player.return.rank1"), td("player.return.rank2"), td("player.return.rank3")];
  const curve = (answer.curve || [])
    .filter((pt) => pt.match >= 1 && pt.match <= 3 && Number.isFinite(pt.share))
    .sort((a, b) => a.match - b.match)
    .map((pt) => td("player.return.curveItem", { pct: Math.round(pt.share * 100), rank: ranks[pt.match - 1] }));
  return {
    headline: td("player.return.headline", {
      days: td(pluralKey("player.return.days", absence.days), {
        count: formatLocalizedNumber(absence.days, 0, locale),
      }),
      missed: td(pluralKey("player.return.missed", absence.matchesMissed), {
        count: formatLocalizedNumber(absence.matchesMissed, 0, locale),
      }),
      back: backDate ? td("player.return.backOn", { date: backDate }) : "",
    }),
    since: td("player.return.since", {
      matches: t
        ? t(pluralKey("common.match", answer.matchesBack), {
            count: formatLocalizedNumber(answer.matchesBack, 0, locale),
          })
        : String(answer.matchesBack),
      minutesBack: formatLocalizedNumber(answer.minutesBack, 0, locale),
      usual: formatLocalizedNumber(answer.usualMinutes, 0, locale),
    }),
    base: curve.length ? td("player.return.base", { curve: curve.join(", ") }) : null,
  };
}

export function localizeFacedSummary(answer, td, lang = DEFAULT_LANGUAGE, locale = "fr-FR") {
  if (!answer || !(answer.shots > 0) || !Number.isFinite(answer.xgot) || !Number.isFinite(answer.prevented) || !td) {
    return null;
  }
  const place =
    answer.rank >= 1 && answer.keepers >= 1
      ? td("player.faced.place", {
          rank: formatOrdinal(answer.rank, lang),
          keepers: formatLocalizedNumber(answer.keepers, 0, locale),
          minShots: formatLocalizedNumber(answer.minShots, 0, locale),
        })
      : answer.minShots
        ? td("player.faced.noPlace", { minShots: formatLocalizedNumber(answer.minShots, 0, locale) })
        : "";
  const shotsPart = td(pluralKey("player.faced.shots", answer.shots), {
    count: formatLocalizedNumber(answer.shots, 0, locale),
  });
  const goalsPart = td(pluralKey("player.faced.goals", answer.goals), {
    count: formatLocalizedNumber(answer.goals, 0, locale),
  });
  const preventedPart = td(Math.abs(answer.prevented) < 2 ? "player.faced.prevented_one" : "player.faced.prevented_other", {
    value: formatLocalizedNumber(answer.prevented, 1, locale, { signed: true }),
  });
  return {
    headline: `${shotsPart} · ${goalsPart}`,
    reading: td("player.faced.reading", {
      xgot: formatLocalizedNumber(answer.xgot, 1, locale),
      prevented: preventedPart,
      per100: formatLocalizedNumber(answer.per100, 1, locale, { signed: true }),
      place,
    }),
  };
}

/** Localized caption for one of the 6 report slides (/rapport). */
export function localizeReportSlideTitle(kind, index, td, fallback = "") {
  if (!td || !kind) return fallback;
  const key = `report.slide.${kind}.${index}`;
  const value = td(key);
  return value && value !== key ? value : fallback;
}

/** Localized X/social thread companion text matching `services/reports.js` `reportThread`. */
export function localizeReportThread(report, td, lang = DEFAULT_LANGUAGE, locale = "fr-FR") {
  if (!report || !td) return "";
  const fmt = (value, digits = 0) => (value == null ? "—" : formatLocalizedNumber(value, digits, locale));
  const parts = [];
  if (report.kind === "player") {
    const p = report.player;
    const s = report.seasonStats;
    const power = report.power;
    const subject = `${p.name}${p.team ? ` (${p.team.name})` : ""}`;
    parts.push(td("report.thread.inSixImages", { subject }));
    if (power?.score != null) {
      parts.push(
        td("report.thread.playerPower", {
          score: fmt(power.score, 0),
          rank: formatOrdinal(power.rank, lang),
        }),
      );
    }
    const goalsCount = s.totals.goals ?? 0;
    const assistsCount = s.totals.assists ?? 0;
    parts.push(
      td("report.thread.playerSeason", {
        goals: td(pluralKey("report.thread.goals", goalsCount), { count: fmt(s.totals.goals, 0) }),
        assists: td(pluralKey("report.thread.assists", assistsCount), { count: fmt(s.totals.assists, 0) }),
        matches: fmt(s.matches, 0),
      }),
    );
  } else if (report.kind === "club") {
    const r = report.record;
    const power = report.power;
    const o = report.outlook;
    parts.push(td("report.thread.inSixImages", { subject: report.club.name }));
    if (power?.score != null) {
      parts.push(
        td("report.thread.clubPower", {
          score: fmt(power.score, 0),
          rank: formatOrdinal(power.rank, lang),
        }),
      );
    }
    parts.push(
      td("report.thread.clubRecord", {
        wins: td(pluralKey("report.thread.wins", r.wins), { count: fmt(r.wins, 0) }),
        draws: td(pluralKey("report.thread.draws", r.draws), { count: fmt(r.draws, 0) }),
        losses: td(pluralKey("report.thread.losses", r.losses), { count: fmt(r.losses, 0) }),
      }),
    );
    if (o) parts.push(td("report.thread.titleChance", { pct: fmt(o.title, 0) }));
  } else {
    const m = report.match;
    const best = report.playerOfMatch;
    const subject = `${m.home.name} ${m.home.score ?? ""}–${m.away.score ?? ""} ${m.away.name}`;
    parts.push(td("report.thread.inSixImages", { subject }));
    if (report.xg) parts.push(`xG ${fmt(report.xg.home, 2)}–${fmt(report.xg.away, 2)}.`);
    if (best) parts.push(td("report.thread.potm", { name: best.name, grade: fmt(matchGradeForDisplay(best), 0) }));
  }
  return `${parts.join(" ")}\nvegasport.vercel.app`;
}
