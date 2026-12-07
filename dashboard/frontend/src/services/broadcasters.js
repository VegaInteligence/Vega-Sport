/**
 * Competition × country TV & streaming broadcaster registry (2026/2027 cycle).
 *
 * Pure module (zero DOM / React dependencies) so it can run on both server and client
 * and be tested directly in Node. Supports:
 *   1. Per-match overrides (`match.broadcasts?.[country]`) for future live TV-feed integration.
 *   2. Deterministic kickoff-slot, club-home, date, and final-round rules where rights
 *      packages split cleanly (e.g. Bundesliga Sky/DAZN 2025–2029, Premier League UK
 *      TNT/Sky, UEFA Champions League Prime Video top-pick days, Benfica home BTV,
 *      France UEL/UECL sub-license from Jan 2027).
 *   3. Competition × country rights lookup across 35+ countries / territories.
 */

export const RIGHTS_SEASON = "2026/2027";
export const RIGHTS_REVIEWED_AT = "2026-12-07";

/** Canonical 3-letter country code aliases (ISO-2, ISO-3, and legacy variants -> Vega code). */
const COUNTRY_ALIASES = Object.freeze({
  // ISO-2 -> Vega 3-letter code
  AR: "ARG",
  AT: "AUT",
  AU: "AUS",
  BE: "BEL",
  BR: "BRA",
  CA: "CAN",
  CH: "SUI",
  CL: "CHI",
  CN: "CHN",
  CO: "COL",
  CZ: "CZE",
  DE: "GER",
  DK: "DEN",
  DZ: "ALG",
  EG: "EGY",
  ES: "ESP",
  FI: "FIN",
  FR: "FRA",
  GB: "GBR",
  GR: "GRE",
  HR: "CRO",
  IE: "IRL",
  IL: "ISR",
  IN: "IND",
  IT: "ITA",
  JP: "JPN",
  KR: "KOR",
  MA: "MAR",
  MX: "MEX",
  NL: "NED",
  NO: "NOR",
  PL: "POL",
  PT: "POR",
  QA: "QAT",
  RO: "ROU",
  RS: "SRB",
  RU: "RUS",
  SA: "KSA",
  SE: "SWE",
  SK: "SVK",
  TN: "TUN",
  TR: "TUR",
  UA: "UKR",
  UK: "GBR",
  US: "USA",
  AE: "UAE",
  ZA: "RSA",
  // ISO-3 / legacy -> Vega 3-letter code
  ARE: "UAE",
  CHE: "SUI",
  CHL: "CHI",
  DEU: "GER",
  DNK: "DEN",
  DZA: "ALG",
  ENG: "GBR",
  GRC: "GRE",
  HRV: "CRO",
  IRE: "IRL",
  NLD: "NED",
  PRT: "POR",
  SAU: "KSA",
  SCO: "GBR",
  WAL: "GBR",
  ZAF: "RSA",
});

/** Broadcast territory folding for shared rights markets. */
const TERRITORY_MAP = Object.freeze({
  KSA: "MENA",
  QAT: "MENA",
  UAE: "MENA",
  EGY: "MENA",
  MAR: "MENA",
  TUN: "MENA",
  ALG: "MENA",
});

/** Country fallback by UI language when neither preference nor edge geo header is set. */
export const LANGUAGE_DEFAULT_COUNTRY = Object.freeze({
  fr: "FRA",
  en: "GBR",
  es: "ESP",
  de: "GER",
  it: "ITA",
  nl: "NED",
  pt: "POR",
  ru: "RUS",
});

/** Flag-icons codes for countries selectable in the broadcaster country menu. */
export const BROADCAST_COUNTRY_FLAGS = Object.freeze({
  ALG: "dz",
  ARG: "ar",
  AUS: "au",
  AUT: "at",
  BEL: "be",
  BRA: "br",
  CAN: "ca",
  COL: "co",
  CRO: "hr",
  CZE: "cz",
  DEN: "dk",
  EGY: "eg",
  ESP: "es",
  FIN: "fi",
  FRA: "fr",
  GBR: "gb",
  GER: "de",
  GRE: "gr",
  IND: "in",
  IRL: "ie",
  ITA: "it",
  JPN: "jp",
  KOR: "kr",
  KSA: "sa",
  MAR: "ma",
  MEX: "mx",
  NED: "nl",
  NOR: "no",
  POL: "pl",
  POR: "pt",
  QAT: "qa",
  ROU: "ro",
  RSA: "za",
  RUS: "ru",
  SRB: "rs",
  SUI: "ch",
  SWE: "se",
  TUN: "tn",
  TUR: "tr",
  UAE: "ae",
  UKR: "ua",
  USA: "us",
});

/** Ordered list of featured broadcast markets shown in the country picker. */
export const BROADCAST_COUNTRIES = Object.freeze([
  "FRA",
  "RUS",
  "GBR",
  "ESP",
  "GER",
  "ITA",
  "POR",
  "NED",
  "BEL",
  "SUI",
  "AUT",
  "USA",
  "CAN",
  "BRA",
  "ARG",
  "MEX",
  "TUR",
  "POL",
  "GRE",
  "DEN",
  "NOR",
  "SWE",
  "IRL",
  "CZE",
  "ROU",
  "CRO",
  "SRB",
  "UKR",
  "KSA",
  "QAT",
  "UAE",
  "MAR",
  "ALG",
  "TUN",
  "EGY",
  "RSA",
  "AUS",
  "JPN",
  "KOR",
  "IND",
]);

/** Broadcaster metadata catalog. */
export const BROADCASTERS = Object.freeze({
  // France
  ligue1_plus: Object.freeze({ id: "ligue1_plus", name: "Ligue 1+", kind: "stream", accent: "#2d6cdf", url: "https://www.ligue1.com/" }),
  dazn: Object.freeze({ id: "dazn", name: "DAZN", kind: "stream", accent: "#d4d42b", url: "https://www.dazn.com/" }),
  canal_plus: Object.freeze({ id: "canal_plus", name: "Canal+", kind: "tv", accent: "#e5e7eb", url: "https://www.canalplus.com/" }),
  bein_sports: Object.freeze({ id: "bein_sports", name: "beIN Sports", kind: "tv", accent: "#7c3aed", url: "https://www.beinsports.com/" }),
  disney_plus: Object.freeze({ id: "disney_plus", name: "Disney+", kind: "stream", accent: "#1d8cf8", url: "https://www.disneyplus.com/" }),
  france_tv: Object.freeze({ id: "france_tv", name: "France TV", kind: "fta", accent: "#38bdf8", url: "https://www.france.tv/" }),
  m6: Object.freeze({ id: "m6", name: "M6", kind: "fta", accent: "#ef4444", url: "https://www.m6.fr/" }),
  tf1: Object.freeze({ id: "tf1", name: "TF1", kind: "fta", accent: "#2563eb", url: "https://www.tf1.fr/" }),

  // Russia
  okko: Object.freeze({ id: "okko", name: "Okko", kind: "stream", accent: "#6d28d9", url: "https://okko.tv/sport" }),
  match_tv: Object.freeze({ id: "match_tv", name: "Match TV", kind: "fta", accent: "#e11d48", url: "https://matchtv.ru/" }),
  match_premier: Object.freeze({ id: "match_premier", name: "Match Premier", kind: "tv", accent: "#f43f5e", url: "https://matchtv.ru/" }),

  // UK & Ireland
  sky_sports: Object.freeze({ id: "sky_sports", name: "Sky Sports", kind: "tv", accent: "#ef4444", url: "https://www.skysports.com/" }),
  tnt_sports: Object.freeze({ id: "tnt_sports", name: "TNT Sports", kind: "tv", accent: "#d946ef", url: "https://www.tntsports.co.uk/" }),
  prime_video: Object.freeze({ id: "prime_video", name: "Prime Video", kind: "stream", accent: "#00a8e1", url: "https://www.primevideo.com/" }),
  premier_sports: Object.freeze({ id: "premier_sports", name: "Premier Sports", kind: "tv", accent: "#10b981", url: "https://www.premiersports.com/" }),
  bbc: Object.freeze({ id: "bbc", name: "BBC Sport", kind: "fta", accent: "#facc15", url: "https://www.bbc.co.uk/sport" }),
  itv: Object.freeze({ id: "itv", name: "ITV", kind: "fta", accent: "#22d3ee", url: "https://www.itv.com/" }),
  rte: Object.freeze({ id: "rte", name: "RTÉ", kind: "fta", accent: "#16a34a", url: "https://www.rte.ie/sport/" }),

  // Spain
  movistar: Object.freeze({ id: "movistar", name: "Movistar Plus+", kind: "tv", accent: "#0ea5e9", url: "https://www.movistarplus.es/" }),
  rtve: Object.freeze({ id: "rtve", name: "RTVE", kind: "fta", accent: "#f97316", url: "https://www.rtve.es/deportes/" }),

  // Germany / Austria / Switzerland
  sky_de: Object.freeze({ id: "sky_de", name: "Sky Sport", kind: "tv", accent: "#3b82f6", url: "https://sport.sky.de/" }),
  rtl: Object.freeze({ id: "rtl", name: "RTL / RTL+", kind: "fta", accent: "#ec4899", url: "https://plus.rtl.de/" }),
  ard_zdf: Object.freeze({ id: "ard_zdf", name: "ARD / ZDF", kind: "fta", accent: "#0284c7", url: "https://www.sportschau.de/" }),
  magenta_tv: Object.freeze({ id: "magenta_tv", name: "MagentaTV", kind: "tv", accent: "#e11d74", url: "https://www.magentasport.de/" }),
  orf_servus: Object.freeze({ id: "orf_servus", name: "ORF / ServusTV", kind: "fta", accent: "#ef4444", url: "https://sport.orf.at/" }),
  blue_sport: Object.freeze({ id: "blue_sport", name: "blue Sport", kind: "tv", accent: "#2563eb", url: "https://www.blueplus.ch/" }),
  srg_ssr: Object.freeze({ id: "srg_ssr", name: "RTS / SRF / RSI", kind: "fta", accent: "#dc2626", url: "https://www.rts.ch/sport/" }),

  // Italy
  sky_it: Object.freeze({ id: "sky_it", name: "Sky Sport", kind: "tv", accent: "#2563eb", url: "https://sport.sky.it/" }),
  mediaset: Object.freeze({ id: "mediaset", name: "Mediaset", kind: "fta", accent: "#0ea5e9", url: "https://mediasetinfinity.mediaset.it/" }),
  rai: Object.freeze({ id: "rai", name: "RAI", kind: "fta", accent: "#3b82f6", url: "https://www.raisport.rai.it/" }),

  // Portugal
  sport_tv: Object.freeze({ id: "sport_tv", name: "Sport TV", kind: "tv", accent: "#f59e0b", url: "https://www.sporttv.pt/" }),
  btv: Object.freeze({ id: "btv", name: "BTV", kind: "tv", accent: "#dc2626", url: "https://www.slbenfica.pt/btv" }),
  canal_11: Object.freeze({ id: "canal_11", name: "Canal 11", kind: "tv", accent: "#16a34a", url: "https://www.canal11.pt/" }),
  rtp: Object.freeze({ id: "rtp", name: "RTP", kind: "fta", accent: "#0284c7", url: "https://www.rtp.pt/" }),

  // Netherlands & Belgium
  espn_nl: Object.freeze({ id: "espn_nl", name: "ESPN", kind: "tv", accent: "#ef4444", url: "https://www.espn.nl/" }),
  ziggo: Object.freeze({ id: "ziggo", name: "Ziggo Sport", kind: "tv", accent: "#f97316", url: "https://www.ziggosport.nl/" }),
  viaplay: Object.freeze({ id: "viaplay", name: "Viaplay", kind: "stream", accent: "#f43f5e", url: "https://viaplay.com/" }),
  nos: Object.freeze({ id: "nos", name: "NOS", kind: "fta", accent: "#ef4444", url: "https://nos.nl/sport" }),
  proximus: Object.freeze({ id: "proximus", name: "Pickx+ Sports", kind: "tv", accent: "#7c3aed", url: "https://www.pickx.be/" }),
  play_sports: Object.freeze({ id: "play_sports", name: "Play Sports", kind: "tv", accent: "#f59e0b", url: "https://www.playsports.be/" }),
  rtl_be: Object.freeze({ id: "rtl_be", name: "RTL Sports", kind: "fta", accent: "#ef4444", url: "https://www.rtl.be/sport/" }),

  // Americas
  nbc_peacock: Object.freeze({ id: "nbc_peacock", name: "NBC / Peacock", kind: "stream", accent: "#eab308", url: "https://www.peacocktv.com/sports/premier-league" }),
  espn_plus: Object.freeze({ id: "espn_plus", name: "ESPN+", kind: "stream", accent: "#ef4444", url: "https://www.espn.com/soccer/" }),
  paramount_plus: Object.freeze({ id: "paramount_plus", name: "Paramount+", kind: "stream", accent: "#2563eb", url: "https://www.paramountplus.com/" }),
  usa_network: Object.freeze({ id: "usa_network", name: "USA Network", kind: "tv", accent: "#60a5fa", url: "https://www.nbcsports.com/" }),
  fox_sports: Object.freeze({ id: "fox_sports", name: "FOX Sports", kind: "tv", accent: "#3b82f6", url: "https://www.foxsports.com/soccer" }),
  tudn: Object.freeze({ id: "tudn", name: "TUDN / ViX", kind: "tv", accent: "#22c55e", url: "https://www.tudn.com/" }),
  apple_tv: Object.freeze({ id: "apple_tv", name: "Apple TV", kind: "stream", accent: "#e5e7eb", url: "https://tv.apple.com/" }),
  fubo: Object.freeze({ id: "fubo", name: "Fubo", kind: "stream", accent: "#f97316", url: "https://www.fubo.tv/" }),
  tsn: Object.freeze({ id: "tsn", name: "TSN / RDS", kind: "tv", accent: "#dc2626", url: "https://www.tsn.ca/soccer" }),
  espn_latam: Object.freeze({ id: "espn_latam", name: "ESPN / Disney+", kind: "stream", accent: "#ef4444", url: "https://www.disneyplus.com/" }),
  tnt_max_br: Object.freeze({ id: "tnt_max_br", name: "TNT Sports / Max", kind: "stream", accent: "#6366f1", url: "https://www.max.com/" }),
  globo: Object.freeze({ id: "globo", name: "Globo / SporTV", kind: "tv", accent: "#16a34a", url: "https://ge.globo.com/" }),
  caze_tv: Object.freeze({ id: "caze_tv", name: "CazéTV", kind: "stream", accent: "#facc15", url: "https://www.youtube.com/@CazeTV" }),
  sbt: Object.freeze({ id: "sbt", name: "SBT", kind: "fta", accent: "#38bdf8", url: "https://www.sbt.com.br/" }),
  tnt_sports_ar: Object.freeze({ id: "tnt_sports_ar", name: "TNT Sports", kind: "tv", accent: "#38bdf8", url: "https://tntsports.com.ar/" }),
  sky_mx: Object.freeze({ id: "sky_mx", name: "Sky Sports", kind: "tv", accent: "#0ea5e9", url: "https://www.sky.com.mx/" }),
  caliente_tv: Object.freeze({ id: "caliente_tv", name: "Caliente TV / Max", kind: "stream", accent: "#ef4444", url: "https://www.max.com/" }),
  dfb_play: Object.freeze({ id: "dfb_play", name: "DFB Play", kind: "stream", accent: "#22c55e", url: "https://www.dfbplay.tv/" }),

  // Rest of Europe
  trt_tabii: Object.freeze({ id: "trt_tabii", name: "TRT / tabii", kind: "stream", accent: "#0ea5e9", url: "https://www.tabii.com/" }),
  s_sport: Object.freeze({ id: "s_sport", name: "S Sport Plus", kind: "stream", accent: "#f97316", url: "https://www.ssportplus.com/" }),
  tivibu: Object.freeze({ id: "tivibu", name: "Tivibu Spor", kind: "tv", accent: "#2563eb", url: "https://www.tivibu.com.tr/" }),
  canal_plus_pl: Object.freeze({ id: "canal_plus_pl", name: "Canal+ Sport", kind: "tv", accent: "#e5e7eb", url: "https://www.canalplus.com/pl/" }),
  eleven_pl: Object.freeze({ id: "eleven_pl", name: "Eleven Sports", kind: "tv", accent: "#ef4444", url: "https://www.elevensports.pl/" }),
  polsat: Object.freeze({ id: "polsat", name: "Polsat Sport", kind: "tv", accent: "#f59e0b", url: "https://www.polsatsport.pl/" }),
  cosmote: Object.freeze({ id: "cosmote", name: "Cosmote Sport", kind: "tv", accent: "#22c55e", url: "https://www.cosmotetv.gr/" }),
  nova_gr: Object.freeze({ id: "nova_gr", name: "Nova Sports", kind: "tv", accent: "#38bdf8", url: "https://www.novasports.gr/" }),
  tv2_nordic: Object.freeze({ id: "tv2_nordic", name: "TV 2 Play", kind: "stream", accent: "#8b5cf6", url: "https://play.tv2.no/" }),
  digi_sport: Object.freeze({ id: "digi_sport", name: "Digi Sport", kind: "tv", accent: "#0ea5e9", url: "https://www.digisport.ro/" }),
  prima_sport: Object.freeze({ id: "prima_sport", name: "Prima Sport", kind: "tv", accent: "#f97316", url: "https://www.primasport.ro/" }),
  arena_sport: Object.freeze({ id: "arena_sport", name: "Arena Sport", kind: "tv", accent: "#2563eb", url: "https://www.tvarenasport.com/" }),
  nova_cz: Object.freeze({ id: "nova_cz", name: "Nova Sport", kind: "tv", accent: "#38bdf8", url: "https://sport.tn.nova.cz/" }),
  megogo: Object.freeze({ id: "megogo", name: "MEGOGO", kind: "stream", accent: "#10b981", url: "https://megogo.net/" }),
  setanta: Object.freeze({ id: "setanta", name: "Setanta Sports", kind: "stream", accent: "#facc15", url: "https://setantasports.com/" }),

  // Middle East, Africa & Asia-Pacific
  ssc_shahid: Object.freeze({ id: "ssc_shahid", name: "SSC / Shahid", kind: "stream", accent: "#10b981", url: "https://shahid.mbc.net/" }),
  supersport: Object.freeze({ id: "supersport", name: "SuperSport", kind: "tv", accent: "#2563eb", url: "https://supersport.com/" }),
  stan_sport: Object.freeze({ id: "stan_sport", name: "Stan Sport", kind: "stream", accent: "#2563eb", url: "https://www.stan.com.au/sport" }),
  optus_sport: Object.freeze({ id: "optus_sport", name: "Optus Sport", kind: "stream", accent: "#eab308", url: "https://sport.optus.com.au/" }),
  paramount_au: Object.freeze({ id: "paramount_au", name: "Paramount+", kind: "stream", accent: "#2563eb", url: "https://www.paramountplus.com/au/" }),
  u_next: Object.freeze({ id: "u_next", name: "U-NEXT", kind: "stream", accent: "#0ea5e9", url: "https://video.unext.jp/" }),
  wowow: Object.freeze({ id: "wowow", name: "WOWOW", kind: "tv", accent: "#2563eb", url: "https://www.wowow.co.jp/sports/" }),
  spotv: Object.freeze({ id: "spotv", name: "SPOTV NOW", kind: "stream", accent: "#10b981", url: "https://www.spotvnow.co.kr/" }),
  coupang: Object.freeze({ id: "coupang", name: "Coupang Play", kind: "stream", accent: "#0ea5e9", url: "https://www.coupangplay.com/" }),
  sony_liv: Object.freeze({ id: "sony_liv", name: "Sony LIV", kind: "stream", accent: "#6366f1", url: "https://www.sonyliv.com/" }),
  jio_hotstar: Object.freeze({ id: "jio_hotstar", name: "JioHotstar", kind: "stream", accent: "#2563eb", url: "https://www.hotstar.com/" }),
  fancode: Object.freeze({ id: "fancode", name: "FanCode", kind: "stream", accent: "#f97316", url: "https://www.fancode.com/" }),
});

/** Normalize any country code (ISO-2, ISO-3, Vega 3-letter) to a Vega 3-letter code. */
export function normalizeBroadcastCountry(code) {
  if (typeof code !== "string") return null;
  const raw = code.trim().toUpperCase();
  if (!raw || raw === "NONE" || raw === "XX" || raw === "T1") return null;
  const mapped = COUNTRY_ALIASES[raw] || raw;
  return Object.hasOwn(BROADCAST_COUNTRY_FLAGS, mapped) ? mapped : null;
}

/** Map a normalized Vega country code to its broadcast rights territory key. */
export function broadcastTerritory(country) {
  const code = normalizeBroadcastCountry(country);
  if (!code) return null;
  return TERRITORY_MAP[code] || code;
}

/** Flag-icons code for any supported broadcast country. */
export function broadcastCountryFlag(country) {
  const code = normalizeBroadcastCountry(country);
  return code ? BROADCAST_COUNTRY_FLAGS[code] || null : null;
}

/** Local weekday (0=Sun..6=Sat) & minutes since midnight in a given IANA timezone. */
function localKickoffParts(timeUtc, timeZone) {
  if (!timeUtc) return null;
  const ts = Date.parse(timeUtc);
  if (!Number.isFinite(ts)) return null;
  try {
    const parts = new Intl.DateTimeFormat("en-GB", {
      timeZone,
      weekday: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(new Date(ts));
    const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
    const dayIdx = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 }[map.weekday];
    const hour = Number(map.hour) % 24;
    const minute = Number(map.minute);
    if (dayIdx === undefined || !Number.isFinite(hour) || !Number.isFinite(minute)) return null;
    return { day: dayIdx, minutes: hour * 60 + minute };
  } catch {
    return null;
  }
}

function matchDateIso(match) {
  const raw = match?.timeUtc || match?.time_utc || match?.date || "";
  const m = String(raw).match(/^(\d{4}-\d{2}-\d{2})/);
  return m ? m[1] : null;
}

function isFinalRound(match) {
  const round = String(match?.roundName || match?.round_name || match?.stage || "").trim();
  return /^final(?:e)?$/i.test(round);
}

function homeTeamName(match) {
  return String(match?.home?.name || match?.home_team?.name || "").toLowerCase();
}

/** Helper to turn channel IDs or descriptor objects into frozen resolved channel records. */
function expandChannels(entries) {
  if (!Array.isArray(entries)) return [];
  const out = [];
  const seen = new Set();
  for (const item of entries) {
    const id = typeof item === "string" ? item : item?.id;
    if (!id || seen.has(id)) continue;
    const base = BROADCASTERS[id];
    if (base) {
      seen.add(id);
      out.push(
        typeof item === "string"
          ? base
          : Object.freeze({ ...base, ...(item.noteKey ? { noteKey: item.noteKey } : {}) }),
      );
    } else if (item && typeof item === "object" && item.name) {
      seen.add(id);
      out.push(
        Object.freeze({
          id,
          name: String(item.name),
          kind: item.kind || "tv",
          accent: item.accent || "#94a3b8",
          url: item.url || null,
          ...(item.noteKey ? { noteKey: item.noteKey } : {}),
        }),
      );
    }
  }
  return out;
}

/**
 * Competition rights definitions.
 * Each country entry is either:
 *   - `["channel_id"]` (single broadcaster -> precision "exclusive")
 *   - `["ch1", "ch2"]` (shared rights -> precision "competition")
 *   - `(match) => { channels: [...], precision: "exclusive" | "slot" | "competition" | "match" }`
 */
const COMPETITION_RIGHTS = Object.freeze({
  // ── Ligue 1 (France) ────────────────────────────────────────────────────────
  l_3FJFUl: Object.freeze({
    FRA: () => ({
      channels: [
        "ligue1_plus",
        { id: "dazn", noteKey: "partnerDistributor" },
      ],
      precision: "competition",
    }),
    RUS: ["okko"],
    GBR: ["ligue1_plus"],
    IRL: ["ligue1_plus"],
    ESP: ["dazn"],
    GER: ["dazn"],
    AUT: ["dazn"],
    SUI: ["dazn", "blue_sport"],
    ITA: ["ligue1_plus"],
    POR: ["sport_tv"],
    NED: ["viaplay"],
    BEL: ["dazn"],
    USA: ["bein_sports"],
    CAN: ["bein_sports"],
    BRA: ["caze_tv"],
    ARG: ["espn_latam"],
    MEX: ["caliente_tv"],
    TUR: ["bein_sports"],
    POL: ["eleven_pl"],
    GRE: ["nova_gr"],
    DEN: ["viaplay"],
    NOR: ["viaplay"],
    SWE: ["viaplay"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["bein_sports"],
    JPN: ["dazn"],
    KOR: ["coupang"],
    IND: ["fancode"],
  }),

  // ── UEFA Champions League ───────────────────────────────────────────────────
  l_0bfbkO: Object.freeze({
    FRA: (match) => ({
      channels: isFinalRound(match)
        ? ["canal_plus", { id: "m6", noteKey: "finalFreeToAir" }]
        : ["canal_plus"],
      precision: "exclusive",
    }),
    RUS: ["okko"],
    GBR: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/London");
      if (slot && slot.day === 2) {
        return {
          channels: ["tnt_sports", { id: "prime_video", noteKey: "tuesdayTopPick" }],
          precision: "slot",
        };
      }
      if (slot && slot.day === 3) {
        return { channels: ["tnt_sports"], precision: "slot" };
      }
      return {
        channels: ["tnt_sports", { id: "prime_video", noteKey: "tuesdayTopPick" }],
        precision: "competition",
      };
    },
    IRL: ["rte", "tnt_sports", "premier_sports"],
    ESP: ["movistar"],
    GER: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/Berlin");
      if (slot && slot.day === 2) {
        return {
          channels: ["dazn", { id: "prime_video", noteKey: "tuesdayTopPick" }],
          precision: "slot",
        };
      }
      if (slot && slot.day === 3) {
        return { channels: ["dazn"], precision: "slot" };
      }
      return {
        channels: ["dazn", { id: "prime_video", noteKey: "tuesdayTopPick" }],
        precision: "competition",
      };
    },
    AUT: ["sky_de", "canal_plus"],
    SUI: ["blue_sport", "srg_ssr"],
    ITA: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/Rome");
      if (slot && slot.day === 3) {
        return {
          channels: ["sky_it", { id: "prime_video", noteKey: "wednesdayTopPick" }],
          precision: "slot",
        };
      }
      if (slot && slot.day === 2) {
        return { channels: ["sky_it"], precision: "slot" };
      }
      return {
        channels: ["sky_it", { id: "prime_video", noteKey: "wednesdayTopPick" }],
        precision: "competition",
      };
    },
    POR: ["sport_tv", "dazn"],
    NED: ["ziggo"],
    BEL: ["proximus", "rtl_be", "play_sports"],
    USA: ["paramount_plus", "tudn"],
    CAN: ["dazn"],
    BRA: ["tnt_max_br", "sbt"],
    ARG: ["espn_latam", "fox_sports"],
    MEX: ["caliente_tv", "tnt_max_br"],
    TUR: ["trt_tabii"],
    POL: ["canal_plus_pl"],
    GRE: ["cosmote"],
    DEN: ["viaplay"],
    NOR: ["tv2_nordic"],
    SWE: ["viaplay"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["stan_sport"],
    JPN: ["wowow"],
    KOR: ["spotv"],
    IND: ["sony_liv"],
  }),

  // ── UEFA Europa League ──────────────────────────────────────────────────────
  l_38d9HA: Object.freeze({
    FRA: (match) => {
      const day = matchDateIso(match);
      if (day && day >= "2027-01-01") {
        return { channels: ["bein_sports"], precision: "exclusive" };
      }
      return { channels: ["canal_plus"], precision: "exclusive" };
    },
    RUS: ["okko"],
    GBR: ["tnt_sports"],
    IRL: ["tnt_sports", "premier_sports"],
    ESP: ["movistar"],
    GER: ["rtl", "sky_de"],
    AUT: ["sky_de", "orf_servus"],
    SUI: ["blue_sport", "srg_ssr"],
    ITA: ["sky_it"],
    POR: ["sport_tv", "dazn"],
    NED: ["ziggo"],
    BEL: ["play_sports", "rtl_be", "proximus"],
    USA: ["paramount_plus", "tudn"],
    CAN: ["dazn"],
    BRA: ["caze_tv"],
    ARG: ["espn_latam"],
    MEX: ["espn_latam", "fox_sports"],
    TUR: ["trt_tabii"],
    POL: ["polsat"],
    GRE: ["cosmote"],
    DEN: ["disney_plus"],
    NOR: ["viaplay"],
    SWE: ["disney_plus"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["stan_sport"],
    JPN: ["wowow"],
    KOR: ["spotv"],
    IND: ["sony_liv"],
  }),

  // ── UEFA Conference League ──────────────────────────────────────────────────
  l_2WZ2tt: Object.freeze({
    FRA: (match) => {
      const day = matchDateIso(match);
      if (day && day >= "2027-01-01") {
        return { channels: ["bein_sports"], precision: "exclusive" };
      }
      return { channels: ["canal_plus"], precision: "exclusive" };
    },
    RUS: ["okko"],
    GBR: ["tnt_sports"],
    IRL: ["tnt_sports", "premier_sports"],
    ESP: ["movistar"],
    GER: ["rtl"],
    AUT: ["sky_de", "canal_plus"],
    SUI: ["blue_sport", "srg_ssr"],
    ITA: ["sky_it"],
    POR: ["sport_tv", "dazn"],
    NED: ["ziggo"],
    BEL: ["play_sports", "rtl_be", "proximus"],
    USA: ["paramount_plus", "tudn"],
    CAN: ["dazn"],
    BRA: ["caze_tv"],
    ARG: ["espn_latam"],
    MEX: ["espn_latam", "fox_sports"],
    TUR: ["trt_tabii"],
    POL: ["polsat"],
    GRE: ["cosmote"],
    DEN: ["disney_plus"],
    NOR: ["viaplay"],
    SWE: ["disney_plus"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["stan_sport"],
    JPN: ["wowow"],
    KOR: ["spotv"],
    IND: ["sony_liv"],
  }),

  // ── Premier League (England) ────────────────────────────────────────────────
  l_4WFCIZ: Object.freeze({
    FRA: ["canal_plus"],
    // Note: official Premier League rights remain suspended in Russia.
    GBR: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/London");
      if (slot) {
        if (slot.day === 6 && slot.minutes >= 720 && slot.minutes <= 780) {
          return { channels: ["tnt_sports"], precision: "slot" };
        }
        if (
          slot.day === 0 ||
          slot.day === 1 ||
          slot.day === 5 ||
          (slot.day === 6 && slot.minutes >= 1020)
        ) {
          return { channels: ["sky_sports"], precision: "slot" };
        }
      }
      return { channels: ["sky_sports", "tnt_sports"], precision: "competition" };
    },
    IRL: ["sky_sports", "tnt_sports", "premier_sports"],
    ESP: ["dazn"],
    GER: ["sky_de"],
    AUT: ["sky_de"],
    SUI: ["canal_plus", "sky_de"],
    ITA: ["sky_it"],
    POR: ["dazn"],
    NED: ["viaplay"],
    BEL: ["play_sports", "proximus"],
    USA: ["nbc_peacock"],
    CAN: ["fubo"],
    BRA: ["espn_latam"],
    ARG: ["espn_latam"],
    MEX: ["tnt_max_br", "fox_sports"],
    TUR: ["bein_sports"],
    POL: ["canal_plus_pl"],
    GRE: ["nova_gr"],
    DEN: ["viaplay"],
    NOR: ["viaplay"],
    SWE: ["viaplay"],
    CZE: ["canal_plus"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["setanta"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["optus_sport"],
    JPN: ["u_next"],
    KOR: ["coupang"],
    IND: ["jio_hotstar"],
  }),

  // ── LaLiga (Spain) ──────────────────────────────────────────────────────────
  l_0ErfuF: Object.freeze({
    FRA: ["dazn", "disney_plus"],
    RUS: ["match_tv"],
    GBR: ["premier_sports", "disney_plus"],
    IRL: ["premier_sports", "disney_plus"],
    ESP: ["movistar", "dazn"],
    GER: ["dazn"],
    AUT: ["dazn"],
    SUI: ["dazn", "blue_sport"],
    ITA: ["dazn"],
    POR: ["dazn"],
    NED: ["ziggo"],
    BEL: ["dazn"],
    USA: ["espn_plus"],
    CAN: ["tsn"],
    BRA: ["espn_latam"],
    ARG: ["espn_latam"],
    MEX: ["sky_mx"],
    TUR: ["s_sport"],
    POL: ["eleven_pl", "canal_plus_pl"],
    GRE: ["nova_gr"],
    DEN: ["tv2_nordic"],
    NOR: ["tv2_nordic"],
    SWE: ["tv2_nordic"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["bein_sports"],
    JPN: ["dazn", "u_next"],
    KOR: ["coupang"],
    IND: ["fancode"],
  }),

  // ── Bundesliga (Germany) ────────────────────────────────────────────────────
  l_1Isor4: Object.freeze({
    FRA: ["bein_sports"],
    RUS: ["okko"],
    GBR: ["sky_sports"],
    IRL: ["sky_sports"],
    ESP: ["dazn"],
    GER: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/Berlin");
      if (slot) {
        // 2025–2029 DFL cycle: Fri & Sat singles + Topspiel on Sky, Sat 15:30 Konferenz & Sunday on DAZN.
        if (slot.day === 0) return { channels: ["dazn"], precision: "slot" };
        if (slot.day === 6 && slot.minutes >= 900 && slot.minutes <= 960) {
          return {
            channels: [
              { id: "sky_de", noteKey: "singleMatch" },
              { id: "dazn", noteKey: "konferenz" },
            ],
            precision: "slot",
          };
        }
        if (slot.day === 5 || slot.day === 6 || slot.day === 2 || slot.day === 3) {
          return { channels: ["sky_de"], precision: "slot" };
        }
      }
      return { channels: ["sky_de", "dazn"], precision: "competition" };
    },
    AUT: (match) => {
      const slot = localKickoffParts(match?.timeUtc || match?.time_utc, "Europe/Vienna");
      if (slot && slot.day === 0) return { channels: ["dazn"], precision: "slot" };
      if (slot && slot.day === 6 && slot.minutes >= 900 && slot.minutes <= 960) {
        return {
          channels: [
            { id: "sky_de", noteKey: "singleMatch" },
            { id: "dazn", noteKey: "konferenz" },
          ],
          precision: "slot",
        };
      }
      return { channels: ["sky_de", "dazn"], precision: "competition" };
    },
    SUI: ["sky_de", "dazn"],
    ITA: ["sky_it"],
    POR: ["dazn"],
    NED: ["viaplay"],
    BEL: ["dazn"],
    USA: ["usa_network", "nbc_peacock"],
    CAN: ["dazn"],
    BRA: ["caze_tv", "globo"],
    ARG: ["espn_latam"],
    MEX: ["sky_mx"],
    TUR: ["tivibu", "bein_sports"],
    POL: ["eleven_pl"],
    GRE: ["nova_gr"],
    DEN: ["viaplay"],
    NOR: ["viaplay"],
    SWE: ["viaplay"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["setanta"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["bein_sports"],
    JPN: ["dazn"],
    KOR: ["coupang"],
    IND: ["sony_liv"],
  }),

  // ── Serie A (Italy) ─────────────────────────────────────────────────────────
  l_0ALvwF: Object.freeze({
    FRA: ["dazn"],
    RUS: ["match_tv"],
    GBR: ["dazn", "tnt_sports"],
    IRL: ["dazn", "tnt_sports"],
    ESP: ["dazn"],
    GER: ["dazn"],
    AUT: ["dazn"],
    SUI: ["dazn", "blue_sport"],
    ITA: ["dazn", "sky_it"],
    POR: ["sport_tv"],
    NED: ["ziggo"],
    BEL: ["dazn"],
    USA: ["paramount_plus"],
    CAN: ["fubo"],
    BRA: ["espn_latam"],
    ARG: ["espn_latam"],
    MEX: ["espn_latam"],
    TUR: ["s_sport"],
    POL: ["eleven_pl"],
    GRE: ["cosmote"],
    DEN: ["tv2_nordic"],
    NOR: ["viaplay"],
    SWE: ["tv2_nordic"],
    CZE: ["nova_cz"],
    ROU: ["digi_sport", "prima_sport"],
    CRO: ["arena_sport"],
    SRB: ["arena_sport"],
    UKR: ["megogo"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    AUS: ["bein_sports"],
    JPN: ["dazn"],
    KOR: ["spotv"],
    IND: ["fancode"],
  }),

  // ── Liga Portugal ───────────────────────────────────────────────────────────
  l_4QexZg: Object.freeze({
    FRA: ["bein_sports"],
    RUS: ["match_tv"],
    GBR: ["tnt_sports"],
    POR: (match) => {
      if (homeTeamName(match).includes("benfica")) {
        return { channels: ["btv"], precision: "match" };
      }
      return { channels: ["sport_tv"], precision: "exclusive" };
    },
    ESP: ["dazn"],
    GER: ["dazn"],
    ITA: ["dazn"],
    NED: ["ziggo"],
    USA: ["espn_plus"],
    BRA: ["espn_latam"],
    MENA: ["bein_sports"],
  }),

  // ── Eredivisie (Netherlands) ────────────────────────────────────────────────
  l_4H43wr: Object.freeze({
    FRA: ["dazn"],
    NED: ["espn_nl"],
    BEL: ["play_sports"],
    GBR: ["premier_sports"],
    GER: ["dazn"],
    USA: ["espn_plus"],
    BRA: ["espn_latam"],
    POL: ["polsat"],
    MENA: ["bein_sports"],
  }),

  // ── Domestic 2nd tiers & other major leagues ────────────────────────────────
  l_0275VP: Object.freeze({
    FRA: ["bein_sports"],
    MENA: ["bein_sports"],
  }),
  l_4DWyTT: Object.freeze({
    GBR: ["sky_sports"],
    IRL: ["sky_sports"],
    FRA: ["bein_sports"],
    USA: ["paramount_plus"],
    CAN: ["dazn"],
    GER: ["sky_de"],
    MENA: ["bein_sports"],
  }),
  l_3hvsne: Object.freeze({
    GER: ["sky_de", "rtl"],
    AUT: ["sky_de"],
    SUI: ["sky_de"],
    FRA: ["bein_sports"],
    USA: ["espn_plus"],
  }),
  l_3kyHLd: Object.freeze({
    ESP: ["movistar", "dazn"],
    USA: ["espn_plus"],
  }),
  l_0jy5yE: Object.freeze({
    ITA: ["dazn"],
  }),
  l_2Mh0jT: Object.freeze({
    RUS: ["match_tv", "match_premier"],
  }),
  l_2L6d1F: Object.freeze({
    BEL: ["dazn"],
    NED: ["ziggo"],
    USA: ["espn_plus"],
  }),
  l_0S1uaf: Object.freeze({
    TUR: ["bein_sports"],
    FRA: ["bein_sports"],
    USA: ["bein_sports"],
    MENA: ["bein_sports"],
  }),
  l_1LMdEO: Object.freeze({
    GBR: ["sky_sports", "premier_sports"],
    IRL: ["sky_sports", "premier_sports"],
    USA: ["paramount_plus"],
    MENA: ["bein_sports"],
  }),
  l_4d6Bwl: Object.freeze({
    SUI: ["blue_sport", "srg_ssr"],
  }),
  l_3zsMpo: Object.freeze({
    AUT: ["sky_de"],
    GER: ["sky_de"],
  }),
  l_214sqK: Object.freeze({
    POL: ["canal_plus_pl"],
  }),
  l_3xwVF2: Object.freeze({
    GRE: ["cosmote", "nova_gr"],
  }),
  l_49Zmno: Object.freeze({
    DEN: ["viaplay", "tv2_nordic"],
  }),
  l_0uqFK8: Object.freeze({
    NOR: ["tv2_nordic"],
  }),
  l_0eg6C9: Object.freeze({
    _global: ["apple_tv"],
    USA: ["apple_tv", "fox_sports"],
    CAN: ["apple_tv", "tsn"],
  }),
  l_1D8Xrl: Object.freeze({
    BRA: ["globo", "caze_tv", "prime_video"],
    POR: ["canal_11"],
    USA: ["paramount_plus"],
  }),
  l_45VZuL: Object.freeze({
    ARG: ["espn_latam", "tnt_sports_ar"],
    USA: ["paramount_plus"],
    BRA: ["espn_latam"],
  }),
  l_3v84VE: Object.freeze({
    MEX: ["tudn", "fox_sports", "espn_latam"],
    USA: ["tudn", "fox_sports"],
  }),
  l_0Lpz1f: Object.freeze({
    MENA: ["ssc_shahid"],
    FRA: ["canal_plus"],
    GBR: ["dazn"],
    GER: ["dazn"],
    ESP: ["dazn"],
    ITA: ["dazn"],
    POR: ["sport_tv"],
    USA: ["fox_sports"],
    BRA: ["globo", "caze_tv"],
    RUS: ["okko"],
    IND: ["sony_liv"],
  }),
  l_4MPd7x: Object.freeze({
    AUS: ["paramount_au"],
  }),

  // ── Domestic Cups ───────────────────────────────────────────────────────────
  "open-cup:france-cup": Object.freeze({
    FRA: ["bein_sports", "france_tv"],
    USA: ["bein_sports"],
    GBR: ["bein_sports"],
    MENA: ["bein_sports"],
  }),
  "open-matchday:ENG_CUP_fa-cup": Object.freeze({
    GBR: ["tnt_sports", "bbc"],
    IRL: ["tnt_sports", "bbc"],
    FRA: ["bein_sports"],
    ESP: ["movistar"],
    GER: ["dazn"],
    ITA: ["dazn"],
    POR: ["sport_tv"],
    USA: ["espn_plus"],
    CAN: ["fubo"],
    BRA: ["espn_latam"],
    MENA: ["bein_sports"],
    AUS: ["optus_sport"],
    IND: ["sony_liv"],
  }),
  "open-matchday:ENG_CUP_efl-cup": Object.freeze({
    GBR: ["sky_sports", "itv"],
    IRL: ["sky_sports"],
    FRA: ["bein_sports"],
    ESP: ["dazn"],
    GER: ["sky_de"],
    USA: ["paramount_plus"],
    CAN: ["dazn"],
    BRA: ["espn_latam"],
    MENA: ["bein_sports"],
  }),
  "open-matchday:ESP_CUP_copa-del-rey": Object.freeze({
    ESP: ["rtve", "movistar"],
    FRA: ["dazn"],
    RUS: ["match_tv"],
    GBR: ["premier_sports"],
    GER: ["dazn"],
    ITA: ["dazn"],
    POR: ["sport_tv"],
    USA: ["espn_plus"],
    BRA: ["espn_latam"],
    MENA: ["ssc_shahid"],
  }),
  "open-matchday:GER_CUP_dfb-pokal": Object.freeze({
    GER: ["sky_de", "ard_zdf"],
    AUT: ["sky_de"],
    SUI: ["sky_de"],
    FRA: ["bein_sports"],
    RUS: ["match_tv"],
    GBR: ["premier_sports"],
    USA: ["espn_plus", "dfb_play"],
    BRA: ["espn_latam"],
  }),
  "open-matchday:ITA_CUP_coppa-italia": Object.freeze({
    ITA: ["mediaset"],
    FRA: ["dazn"],
    RUS: ["okko"],
    GBR: ["premier_sports"],
    ESP: ["dazn"],
    GER: ["dazn"],
    POR: ["sport_tv"],
    USA: ["paramount_plus"],
    BRA: ["caze_tv"],
    MENA: ["bein_sports"],
  }),

  // ── International Tournaments ───────────────────────────────────────────────
  l_1XLtP0: Object.freeze({
    FRA: ["m6", "bein_sports"],
    RUS: ["match_tv"],
    GBR: ["bbc", "itv"],
    IRL: ["rte"],
    ESP: ["rtve"],
    GER: ["ard_zdf", "magenta_tv"],
    AUT: ["orf_servus"],
    SUI: ["srg_ssr"],
    ITA: ["rai"],
    POR: ["rtp", "sport_tv"],
    NED: ["nos"],
    BEL: ["rtl_be"],
    USA: ["fox_sports", "tudn"],
    CAN: ["tsn"],
    BRA: ["globo", "caze_tv"],
    ARG: ["tnt_sports_ar"],
    MEX: ["tudn"],
    TUR: ["trt_tabii"],
    MENA: ["bein_sports"],
    AUS: ["optus_sport"],
    IND: ["jio_hotstar"],
  }),
  "open-cup:euro": Object.freeze({
    FRA: ["tf1", "m6", "bein_sports"],
    RUS: ["okko", "match_tv"],
    GBR: ["bbc", "itv"],
    ESP: ["rtve"],
    GER: ["ard_zdf", "rtl", "magenta_tv"],
    ITA: ["rai", "sky_it"],
    POR: ["rtp", "sport_tv"],
    NED: ["nos"],
    USA: ["fox_sports"],
    BRA: ["globo", "caze_tv"],
    MENA: ["bein_sports"],
  }),
  "openligadb:nations-league": Object.freeze({
    FRA: ["tf1", "m6"],
    RUS: ["okko"],
    GBR: ["itv", "prime_video"],
    ESP: ["rtve"],
    GER: ["ard_zdf", "rtl", "dazn"],
    ITA: ["rai"],
    POR: ["rtp", "sport_tv"],
    NED: ["nos", "ziggo"],
    BEL: ["rtl_be", "dazn"],
    USA: ["fox_sports", "tudn"],
    BRA: ["espn_latam", "globo"],
    MENA: ["bein_sports"],
  }),
  "open-cup:club-world-cup": Object.freeze({
    _global: ["dazn"],
    FRA: ["dazn", "tf1"],
    RUS: ["okko"],
    GBR: ["dazn"],
    ESP: ["dazn"],
    GER: ["dazn"],
    ITA: ["dazn"],
    USA: ["dazn", "tnt_sports"],
    BRA: ["dazn", "globo", "caze_tv"],
  }),
  "open-cup:copa-libertadores": Object.freeze({
    BRA: ["globo", "espn_latam", "paramount_plus"],
    ARG: ["espn_latam", "fox_sports"],
    USA: ["bein_sports"],
    FRA: ["bein_sports"],
    ESP: ["dazn"],
    GBR: ["bbc"],
    MENA: ["bein_sports"],
  }),
  "nations-results:copa-america": Object.freeze({
    USA: ["fox_sports", "tudn"],
    BRA: ["globo"],
    ARG: ["tnt_sports_ar"],
    FRA: ["bein_sports"],
    ESP: ["movistar"],
    GBR: ["premier_sports"],
    RUS: ["okko"],
  }),
  "nations-results:afcon": Object.freeze({
    FRA: ["bein_sports"],
    GBR: ["sky_sports"],
    USA: ["bein_sports"],
    MENA: ["bein_sports"],
    RSA: ["supersport"],
    RUS: ["okko"],
  }),
  "uefa-super-cup": Object.freeze({
    FRA: ["canal_plus"],
    RUS: ["okko"],
    GBR: ["tnt_sports"],
    ESP: ["movistar"],
    GER: ["dazn"],
    ITA: ["sky_it"],
    POR: ["sport_tv"],
    NED: ["ziggo"],
    USA: ["paramount_plus"],
    BRA: ["tnt_max_br"],
    MENA: ["bein_sports"],
  }),
});

/** Name-based competition fallback matchers for cup/variant IDs. */
const COMPETITION_NAME_FALLBACKS = Object.freeze([
  [/\bchampions league\b/i, "l_0bfbkO"],
  [/\beuropa league\b/i, "l_38d9HA"],
  [/\bconference league\b/i, "l_2WZ2tt"],
  [/\buefa super ?cup\b/i, "uefa-super-cup"],
  [/\bligue 1\b/i, "l_3FJFUl"],
  [/\bligue 2\b/i, "l_0275VP"],
  [/\bcoupe de france\b/i, "open-cup:france-cup"],
  [/\bfa cup\b/i, "open-matchday:ENG_CUP_fa-cup"],
  [/\b(?:efl|carabao|league) cup\b/i, "open-matchday:ENG_CUP_efl-cup"],
  [/\bcopa del rey\b/i, "open-matchday:ESP_CUP_copa-del-rey"],
  [/\bdfb[- ]?pokal\b/i, "open-matchday:GER_CUP_dfb-pokal"],
  [/\bcoppa italia\b/i, "open-matchday:ITA_CUP_coppa-italia"],
  [/\bclub world cup\b/i, "open-cup:club-world-cup"],
  [/\bworld cup\b|\bcoupe du monde\b/i, "l_1XLtP0"],
  [/\bnations league\b/i, "openligadb:nations-league"],
  [/\beuropean championship\b|\buefa euro\b/i, "open-cup:euro"],
  [/\bcopa libertadores\b/i, "open-cup:copa-libertadores"],
  [/\bcopa am[eé]rica\b/i, "nations-results:copa-america"],
  [/\bafrica cup of nations\b|\bafcon\b/i, "nations-results:afcon"],
  [/\bpremier league\b/i, (m) => (m?.country === "RUS" ? "l_2Mh0jT" : "l_4WFCIZ")],
  [/\bla ?liga\b/i, "l_0ErfuF"],
  [/\bbundesliga\b/i, (m) => (m?.country === "AUT" ? "l_3zsMpo" : "l_1Isor4")],
  [/\bserie a\b/i, (m) => (m?.country === "BRA" ? "l_1D8Xrl" : "l_0ALvwF")],
  [/\bliga portugal\b|\bprimeira liga\b/i, "l_4QexZg"],
  [/\beredivisie\b/i, "l_4H43wr"],
  [/\bmajor league soccer\b|\bmls\b/i, "l_0eg6C9"],
  [/\bsaudi pro league\b/i, "l_0Lpz1f"],
]);

/** Resolve a match object to a key in `COMPETITION_RIGHTS`, or null. */
export function resolveCompetitionRightsKey(match) {
  if (!match) return null;
  const directId = match.leagueId || match.league?.id || match.competitionId || null;
  if (directId && Object.hasOwn(COMPETITION_RIGHTS, directId)) return directId;
  const name = String(match.league?.name || match.league || match.competitionName || "").trim();
  if (!name) return null;
  for (const [pattern, target] of COMPETITION_NAME_FALLBACKS) {
    if (pattern.test(name)) {
      const key = typeof target === "function" ? target(match) : target;
      if (key && Object.hasOwn(COMPETITION_RIGHTS, key)) return key;
    }
  }
  return null;
}

/** Whether a match should show broadcast channels (upcoming or live only). */
export function isBroadcastEligibleMatch(
  match,
  { upcoming = false, running = false, inPlayNoCore = false, isFinishedStatus = false } = {},
) {
  if (!match || isFinishedStatus) return false;
  if (upcoming || running || inPlayNoCore) return true;
  const status = String(match.status || "").toLowerCase();
  return status === "scheduled" || status === "in_play" || status === "live";
}

function evaluateRule(rule, match) {
  if (!rule) return null;
  if (typeof rule === "function") {
    const out = rule(match);
    if (!out) return null;
    const channels = expandChannels(out.channels);
    return {
      channels,
      precision: out.precision || (channels.length === 1 ? "exclusive" : "competition"),
    };
  }
  const channels = expandChannels(rule);
  return {
    channels,
    precision: channels.length === 1 ? "exclusive" : "competition",
  };
}

/**
 * Resolve every country with configured broadcast coverage for a match.
 * Returns normalized Vega 3-letter country codes in canonical order.
 */
export function listCompetitionBroadcastCountries(match) {
  const key = resolveCompetitionRightsKey(match);
  const table = key ? COMPETITION_RIGHTS[key] : null;
  const overrideMap = match?.broadcasts && typeof match.broadcasts === "object" ? match.broadcasts : null;
  if (!table && !overrideMap) return [];
  const hasGlobal = Boolean(table?._global);
  const countries = [];
  for (const code of BROADCAST_COUNTRIES) {
    const territory = broadcastTerritory(code);
    if (
      hasGlobal ||
      (overrideMap && (overrideMap[code] || overrideMap[territory])) ||
      (table && (Object.hasOwn(table, code) || Object.hasOwn(table, territory)))
    ) {
      countries.push(code);
    }
  }
  return countries;
}

/**
 * Resolve the broadcasters for a match in a given country.
 *
 * Returns null only when neither per-match overrides nor the competition registry
 * has any broadcast coverage for the competition in any country.
 * When the competition IS covered globally but has no official broadcaster in the
 * selected country (e.g., Premier League in Russia), returns `{ channels: [], availableCountries: [...] }`.
 */
export function resolveMatchBroadcasters(match, countryCode) {
  if (!match) return null;
  const country = normalizeBroadcastCountry(countryCode);
  const territory = broadcastTerritory(country);
  const competitionKey = resolveCompetitionRightsKey(match);
  const table = competitionKey ? COMPETITION_RIGHTS[competitionKey] : null;
  const overrideMap = match.broadcasts && typeof match.broadcasts === "object" ? match.broadcasts : null;

  if (!table && !overrideMap) return null;

  const availableCountries = listCompetitionBroadcastCountries(match);
  if (!availableCountries.length) return null;

  // 1. Per-match feed override takes priority when present.
  const overrideEntries =
    (country && overrideMap?.[country]) || (territory && overrideMap?.[territory]) || null;
  if (Array.isArray(overrideEntries) && overrideEntries.length) {
    const channels = expandChannels(overrideEntries);
    if (channels.length) {
      return {
        country,
        territory,
        competitionKey,
        season: RIGHTS_SEASON,
        precision: "match",
        channels,
        availableCountries,
      };
    }
  }

  // 2. Competition × country rule (country-specific beats regional territory beats _global).
  const rule =
    (country && table && Object.hasOwn(table, country) ? table[country] : null) ||
    (territory && table && Object.hasOwn(table, territory) ? table[territory] : null) ||
    (table?._global || null);

  const resolved = evaluateRule(rule, match);
  return {
    country,
    territory,
    competitionKey,
    season: RIGHTS_SEASON,
    precision: resolved?.precision || null,
    channels: resolved?.channels || [],
    availableCountries,
  };
}

/**
 * Known TV/streaming rights contract expiry and transition dates.
 * Used by the semi-annual GitHub Actions review workflow (Dec 26 & Aug 1)
 * and tree-shaken out of client UI bundles.
 */
export const RIGHTS_CYCLES = Object.freeze([
  Object.freeze({
    competitionKey: "l_38d9HA",
    competition: "UEFA Europa & Conference League",
    country: "FRA",
    holders: "Canal+ -> beIN Sports",
    validThrough: "2027-01-01",
    notes: "Canal+ sub-licenses UEL/UECL to beIN Sports from Jan 2027 (then Canal+ 2027–2031 cycle).",
  }),
  Object.freeze({
    competitionKey: "l_3FJFUl",
    competition: "Ligue 1",
    country: "FRA",
    holders: "Ligue 1+ / DAZN",
    validThrough: "2027-06-30",
    notes: "Verify LFP 2027–2032 domestic tender outcome (Ligue 1+, beIN Sports, Disney+, DAZN).",
  }),
  Object.freeze({
    competitionKey: "l_3FJFUl",
    competition: "Ligue 1",
    country: "RUS",
    holders: "Okko",
    validThrough: "2027-06-30",
    notes: "Okko Ligue 1 Russian deal runs through end of 2026/27.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Champions League",
    country: "FRA",
    holders: "Canal+ / M6 (Final)",
    validThrough: "2027-06-30",
    notes: "2024–2027 cycle ends; Canal+ renewed 2027–2031 for UCL/UEL/UECL (verify free-to-air Final holder).",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "RUS",
    holders: "Okko",
    validThrough: "2027-06-30",
    notes: "Okko UEFA 2024–2027 cycle ends; verify 2027–2031 Russian rights renewal.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "GBR",
    holders: "TNT Sports / Prime Video",
    validThrough: "2027-06-30",
    notes: "UEFA 2024–2027 UK cycle ends; verify 2027–2031 rights holders and Tuesday top-pick.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "GER",
    holders: "DAZN / Prime Video / RTL",
    validThrough: "2027-06-30",
    notes: "UEFA 2024–2027 Germany cycle ends; verify 2027–2031 rights split.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "ITA",
    holders: "Sky Sport / Prime Video",
    validThrough: "2027-06-30",
    notes: "UEFA 2024–2027 Italy cycle ends; verify 2027–2031 rights split.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "ESP",
    holders: "Movistar Plus+",
    validThrough: "2027-06-30",
    notes: "UEFA 2024–2027 Spain cycle ends; verify 2027–2031 Telefónica/DAZN rights.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "NED",
    holders: "Ziggo Sport",
    validThrough: "2027-06-30",
    notes: "UEFA 2024–2027 Netherlands cycle ends; verify 2027–2031 rights.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "CAN",
    holders: "DAZN -> Paramount+",
    validThrough: "2027-06-30",
    notes: "Canadian UEFA club rights transition from DAZN to Paramount+ starting 2027/28.",
  }),
  Object.freeze({
    competitionKey: "l_0ErfuF",
    competition: "LaLiga",
    country: "ESP",
    holders: "Movistar Plus+ / DAZN",
    validThrough: "2027-06-30",
    notes: "2022–2027 domestic LaLiga rights cycle ends; verify 2027–2032 split.",
  }),
  Object.freeze({
    competitionKey: "l_0ALvwF",
    competition: "Serie A",
    country: "USA",
    holders: "Paramount+",
    validThrough: "2027-06-30",
    notes: "CBS/Paramount+ Serie A US deal runs through 2026/27.",
  }),
  Object.freeze({
    competitionKey: "l_0ALvwF",
    competition: "Serie A",
    country: "ESP",
    holders: "DAZN",
    validThrough: "2027-06-30",
    notes: "DAZN Serie A Spain deal runs through 2026/27.",
  }),
  Object.freeze({
    competitionKey: "l_4WFCIZ",
    competition: "Premier League",
    country: "FRA",
    holders: "Canal+",
    validThrough: "2028-06-30",
    notes: "Canal+ exclusive Premier League France deal runs through 2027/28.",
  }),
  Object.freeze({
    competitionKey: "l_4WFCIZ",
    competition: "Premier League",
    country: "USA",
    holders: "NBC / Peacock",
    validThrough: "2028-06-30",
    notes: "NBC Sports US Premier League deal runs through 2027/28.",
  }),
  Object.freeze({
    competitionKey: "l_4WFCIZ",
    competition: "Premier League",
    country: "GBR",
    holders: "Sky Sports / TNT Sports",
    validThrough: "2029-06-30",
    notes: "2025–2029 UK domestic Premier League cycle.",
  }),
  Object.freeze({
    competitionKey: "l_0ErfuF",
    competition: "LaLiga",
    country: "FRA",
    holders: "DAZN / Disney+",
    validThrough: "2029-06-30",
    notes: "2026–2029 LaLiga France co-broadcast deal.",
  }),
  Object.freeze({
    competitionKey: "l_1Isor4",
    competition: "Bundesliga",
    country: "GER",
    holders: "Sky Sport / DAZN",
    validThrough: "2029-06-30",
    notes: "2025–2029 DFL cycle (Fri/Sat singles Sky, Sat 15:30 Konferenz & Sun DAZN).",
  }),
  Object.freeze({
    competitionKey: "l_1Isor4",
    competition: "Bundesliga",
    country: "RUS",
    holders: "Okko",
    validThrough: "2029-06-30",
    notes: "Okko Bundesliga Russian deal runs through 2028/29.",
  }),
  Object.freeze({
    competitionKey: "l_0ALvwF",
    competition: "Serie A",
    country: "FRA",
    holders: "DAZN",
    validThrough: "2029-06-30",
    notes: "DAZN exclusive Serie A France & DACH deal runs through 2028/29.",
  }),
  Object.freeze({
    competitionKey: "l_0ALvwF",
    competition: "Serie A",
    country: "ITA",
    holders: "DAZN / Sky Sport",
    validThrough: "2029-06-30",
    notes: "2024–2029 domestic Serie A rights cycle.",
  }),
  Object.freeze({
    competitionKey: "l_0bfbkO",
    competition: "UEFA Club Competitions",
    country: "USA",
    holders: "Paramount+ / TUDN",
    validThrough: "2030-06-30",
    notes: "CBS/Paramount+ US UEFA deal runs through 2029/30.",
  }),
  Object.freeze({
    competitionKey: "l_0ErfuF",
    competition: "LaLiga",
    country: "RUS",
    holders: "Match TV",
    validThrough: "2031-06-30",
    notes: "Match TV LaLiga Russian deal runs through 2030/31.",
  }),
  Object.freeze({
    competitionKey: "l_0eg6C9",
    competition: "MLS",
    country: "_global",
    holders: "Apple TV",
    validThrough: "2032-12-31",
    notes: "Global Apple TV MLS Season Pass agreement.",
  }),
]);

/**
 * Audit broadcast rights freshness and upcoming expirations against a reference date.
 * Used by `dashboard/scripts/broadcast-rights-audit.mjs` on the semi-annual review schedule.
 */
export function auditBroadcastRights(referenceDate = new Date(), { horizonDays = 240 } = {}) {
  const ref =
    referenceDate instanceof Date
      ? referenceDate
      : new Date(`${String(referenceDate).slice(0, 10)}T00:00:00Z`);
  const refMs = Date.UTC(ref.getUTCFullYear(), ref.getUTCMonth(), ref.getUTCDate());
  const refIso = new Date(refMs).toISOString().slice(0, 10);
  const reviewedMs = Date.parse(`${RIGHTS_REVIEWED_AT}T00:00:00Z`);
  const daysSinceReview = Number.isFinite(reviewedMs)
    ? Math.max(0, Math.round((refMs - reviewedMs) / 86_400_000))
    : null;
  const horizonMs = refMs + horizonDays * 86_400_000;

  const expired = [];
  const expiringSoon = [];
  const active = [];
  for (const cycle of RIGHTS_CYCLES) {
    const expMs = Date.parse(`${cycle.validThrough}T00:00:00Z`);
    if (!Number.isFinite(expMs)) continue;
    const daysRemaining = Math.round((expMs - refMs) / 86_400_000);
    const entry = { ...cycle, daysRemaining };
    if (expMs < refMs) expired.push(entry);
    else if (expMs <= horizonMs) expiringSoon.push(entry);
    else active.push(entry);
  }
  const byDate = (a, b) => a.validThrough.localeCompare(b.validThrough) || a.competition.localeCompare(b.competition);
  expired.sort(byDate);
  expiringSoon.sort(byDate);
  active.sort(byDate);

  return {
    referenceDate: refIso,
    season: RIGHTS_SEASON,
    reviewedAt: RIGHTS_REVIEWED_AT,
    daysSinceReview,
    stale: daysSinceReview !== null && daysSinceReview >= 180,
    horizonDays,
    expired,
    expiringSoon,
    active,
    stats: {
      competitionsCount: Object.keys(COMPETITION_RIGHTS).length,
      countriesCount: BROADCAST_COUNTRIES.length,
      channelsCount: Object.keys(BROADCASTERS).length,
      trackedCyclesCount: RIGHTS_CYCLES.length,
    },
  };
}
