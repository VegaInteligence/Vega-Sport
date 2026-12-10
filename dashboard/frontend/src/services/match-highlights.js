/**
 * Selection and URL helpers for official YouTube match highlights of finished matches.
 *
 * Country resolution order (respecting YouTube territorial geo-blocking):
 *   1. Visitor's detected IP country (`/api/visitor-country`, ISO-2)
 *   2. Visitor's manual country preference (`preferences.homeCountry`, mapped to ISO-2)
 *   3. Official competition / global channel (`GLOBAL`)
 *   4. Any other official broadcaster video confirmed playable in the visitor's territory
 *      (`worldwide`, preferring the visitor's UI language, then English, then embeddable)
 *
 * Whenever the visitor's IP country is known, videos explicitly geo-blocked in that
 * territory (`region_blocked` includes IP ISO, or non-empty `region_allowed` omits it)
 * are filtered out so the embedded player never shows an unplayable regional error.
 */

const VIDEO_ID_RE = /^[A-Za-z0-9_-]{11}$/;
const NON_YT_VIDEO_ID_RE = /^[A-Za-z0-9_.:-]{3,128}$/;
const ISO2_RE = /^[A-Z]{2}$/;
const YT_THUMB_RE =
  /^https:\/\/i\d*\.ytimg\.com(\/vi\/[A-Za-z0-9_-]{11}\/[A-Za-z0-9_.-]+\.(?:jpg|webp))$/;
const VK_EMBED_RE =
  /^https:\/\/vkvideo\.ru\/video_ext\.php\?[A-Za-z0-9_=&%-]+$/;
const VK_WATCH_RE = /^https:\/\/vkvideo\.ru\/video-?\d+_\d+$/;
const BILIBILI_EMBED_RE =
  /^https:\/\/player\.bilibili\.com\/player\.html\?[A-Za-z0-9_=&%-]+$/;
const BILIBILI_WATCH_RE =
  /^https:\/\/www\.bilibili\.com\/video\/[A-Za-z0-9]+(?:[/?#][^\s]*)?$/;
const SAFE_EXTERNAL_HOSTS = new Set([
  "www.youtube.com",
  "vkvideo.ru",
  "www.bilibili.com",
  "www.miguvideo.com",
  "miguvideo.com",
  "sports.iqiyi.com",
  "www.iqiyi.com",
]);
const SAFE_THUMB_HOST_RE =
  /^(?:i\d*\.ytimg\.com|i\.mycdn\.me|[a-z0-9-]+\.userapi\.com|[a-z0-9-]+\.hdslb\.com)$/;

// Vega 3-letter country code -> ISO-2 territory code (including UK home nations -> GB).
const VEGA_TO_ISO2 = {
  ARG: "AR",
  AUS: "AU",
  AUT: "AT",
  BEL: "BE",
  BOL: "BO",
  BRA: "BR",
  CAN: "CA",
  CHI: "CL",
  CHN: "CN",
  COL: "CO",
  CRO: "HR",
  CYP: "CY",
  CZE: "CZ",
  DEN: "DK",
  ECU: "EC",
  EGY: "EG",
  ENG: "GB",
  ESP: "ES",
  FIN: "FI",
  FRA: "FR",
  GER: "DE",
  GRE: "GR",
  IND: "IN",
  IRL: "IE",
  IRE: "IE",
  ISL: "IS",
  ISR: "IL",
  ITA: "IT",
  JPN: "JP",
  KAZ: "KZ",
  KOR: "KR",
  KSA: "SA",
  LVA: "LV",
  MEX: "MX",
  NED: "NL",
  NOR: "NO",
  PAR: "PY",
  PER: "PE",
  POL: "PL",
  POR: "PT",
  QAT: "QA",
  ROU: "RO",
  RSA: "ZA",
  RUS: "RU",
  SCO: "GB",
  SRB: "RS",
  SUI: "CH",
  SVK: "SK",
  SVN: "SI",
  SWE: "SE",
  THA: "TH",
  TUR: "TR",
  UAE: "AE",
  UKR: "UA",
  USA: "US",
  VEN: "VE",
  WAL: "GB",
};

export function normalizeIso2(value) {
  if (typeof value !== "string") return null;
  const upper = value.trim().toUpperCase();
  return ISO2_RE.test(upper) && upper !== "XX" && upper !== "T1" ? upper : null;
}

export function isoFromHomeCountry(code) {
  if (typeof code !== "string" || !code || code === "none") return null;
  const upper = code.trim().toUpperCase();
  if (ISO2_RE.test(upper)) return upper;
  return VEGA_TO_ISO2[upper] || null;
}

export function validVideoId(value) {
  return typeof value === "string" && VIDEO_ID_RE.test(value) ? value : null;
}

export function highlightPlatform(item) {
  const p = item?.platform;
  return p === "vkvideo" || p === "bilibili" || p === "external"
    ? p
    : "youtube";
}

export function highlightKey(item) {
  return `${highlightPlatform(item)}:${item?.video_id ?? ""}`;
}

export function youtubeEmbedUrl(videoId) {
  const id = validVideoId(videoId);
  return id
    ? `https://www.youtube-nocookie.com/embed/${id}?autoplay=1&rel=0&modestbranding=1`
    : null;
}

export function youtubeWatchUrl(videoId) {
  const id = validVideoId(videoId);
  return id ? `https://www.youtube.com/watch?v=${id}` : null;
}

export function youtubeThumbnailUrl(videoId, candidate) {
  const id = validVideoId(videoId);
  if (!id) return null;
  if (typeof candidate === "string") {
    const m = YT_THUMB_RE.exec(candidate.trim());
    if (m) return `https://i.ytimg.com${m[1]}`;
  }
  return `https://i.ytimg.com/vi/${id}/hqdefault.jpg`;
}

export function highlightEmbedUrl(item) {
  if (!item || item.embeddable === false) return null;
  const platform = highlightPlatform(item);
  if (platform === "youtube") return youtubeEmbedUrl(item.video_id);
  const raw = typeof item.embed_url === "string" ? item.embed_url.trim() : "";
  if (platform === "vkvideo") return VK_EMBED_RE.test(raw) ? raw : null;
  if (platform === "bilibili") return BILIBILI_EMBED_RE.test(raw) ? raw : null;
  return null;
}

export function highlightWatchUrl(item) {
  if (!item) return null;
  const platform = highlightPlatform(item);
  if (platform === "youtube") return youtubeWatchUrl(item.video_id);
  const raw = typeof item.watch_url === "string" ? item.watch_url.trim() : "";
  if (platform === "vkvideo") return VK_WATCH_RE.test(raw) ? raw : null;
  if (platform === "bilibili") return BILIBILI_WATCH_RE.test(raw) ? raw : null;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "https:" &&
      SAFE_EXTERNAL_HOSTS.has(parsed.hostname)
      ? parsed.toString()
      : null;
  } catch {
    return null;
  }
}

export function highlightThumbnailUrl(item) {
  if (!item) return null;
  const platform = highlightPlatform(item);
  if (platform === "youtube")
    return youtubeThumbnailUrl(item.video_id, item.thumbnail_url);
  const raw =
    typeof item.thumbnail_url === "string" ? item.thumbnail_url.trim() : "";
  try {
    const parsed = new URL(raw);
    return parsed.protocol === "https:" &&
      SAFE_THUMB_HOST_RE.test(parsed.hostname)
      ? parsed.toString()
      : null;
  } catch {
    return null;
  }
}

export function validHighlightItem(item) {
  if (!item || typeof item.video_id !== "string") return false;
  const platform = highlightPlatform(item);
  if (platform === "youtube") return Boolean(validVideoId(item.video_id));
  return (
    NON_YT_VIDEO_ID_RE.test(item.video_id) && Boolean(highlightWatchUrl(item))
  );
}

export function formatHighlightDuration(seconds) {
  const n = Number(seconds);
  if (!Number.isFinite(n) || n <= 0) return null;
  const total = Math.round(n);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (v) => String(v).padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`;
}

export function isPlayableInCountry(item, iso) {
  if (!iso) return true;
  if (
    Array.isArray(item?.region_blocked) &&
    item.region_blocked.includes(iso)
  ) {
    return false;
  }
  if (
    Array.isArray(item?.region_allowed) &&
    item.region_allowed.length > 0 &&
    !item.region_allowed.includes(iso)
  ) {
    return false;
  }
  return true;
}

function normalizeLang(value) {
  if (typeof value !== "string") return null;
  const base = value.trim().toLowerCase().split(/[-_]/)[0];
  return /^[a-z]{2}$/.test(base) ? base : null;
}

function langRank(itemLang, prefLang) {
  const code = normalizeLang(itemLang);
  if (prefLang && code === prefLang) return 0;
  if (code === "en") return 1;
  return 2;
}

function isUnrestricted(item) {
  const hasAllow =
    Array.isArray(item?.region_allowed) && item.region_allowed.length > 0;
  const hasBlock =
    Array.isArray(item?.region_blocked) && item.region_blocked.length > 0;
  return !hasAllow && !hasBlock;
}

function rankCandidates(
  items,
  { prefLang = null, preferLanguage = false } = {},
) {
  return [...items].sort((a, b) => {
    if (preferLanguage) {
      const lDiff =
        langRank(a.language, prefLang) - langRank(b.language, prefLang);
      if (lDiff !== 0) return lDiff;
      const embDiff =
        Number(b.embeddable !== false) - Number(a.embeddable !== false);
      if (embDiff !== 0) return embDiff;
      const prioDiff = Number(a.priority ?? 50) - Number(b.priority ?? 50);
      if (prioDiff !== 0) return prioDiff;
    } else {
      const prioDiff = Number(a.priority ?? 50) - Number(b.priority ?? 50);
      if (prioDiff !== 0) return prioDiff;
      const lDiff =
        langRank(a.language, prefLang) - langRank(b.language, prefLang);
      if (lDiff !== 0) return lDiff;
      const embDiff =
        Number(b.embeddable !== false) - Number(a.embeddable !== false);
      if (embDiff !== 0) return embDiff;
    }
    const durDiff =
      Number(b.duration_seconds ?? 0) - Number(a.duration_seconds ?? 0);
    if (durDiff !== 0) return durDiff;
    return String(a.video_id).localeCompare(String(b.video_id));
  });
}

function hasTerritory(item, code) {
  return Array.isArray(item?.territories) && item.territories.includes(code);
}

const MAX_WORLDWIDE_FALLBACKS = 3;

/**
 * Pick the best playable official highlight for the visitor's country, plus any other
 * playable alternatives for that match.
 */
export function selectMatchHighlight(
  highlights = [],
  { detectedIso = null, homeCountry = "", lang = "" } = {},
) {
  const ipIso = normalizeIso2(detectedIso);
  const prefIso = isoFromHomeCountry(homeCountry);
  const prefLang = normalizeLang(lang);
  const valid = (Array.isArray(highlights) ? highlights : []).filter(
    (item) => validHighlightItem(item) && isPlayableInCountry(item, ipIso),
  );
  if (!valid.length)
    return { selected: null, options: [], matchedBy: null, territory: null };

  const buckets = [];
  if (ipIso) {
    const local = rankCandidates(
      valid.filter((item) => hasTerritory(item, ipIso)),
      { prefLang },
    );
    if (local.length)
      buckets.push({ matchedBy: "detected", territory: ipIso, items: local });
  }
  if (prefIso && prefIso !== ipIso) {
    // When physical IP differs from manual homeCountry, only allow preference videos whose
    // regional playback restrictions were actually verified (never leak unverified RSS rows
    // from a domestic broadcaster across borders).
    const preferred = rankCandidates(
      valid.filter(
        (item) =>
          hasTerritory(item, prefIso) &&
          (!ipIso || item.region_verified !== false),
      ),
      { prefLang },
    );
    if (preferred.length)
      buckets.push({
        matchedBy: "preference",
        territory: prefIso,
        items: preferred,
      });
  }
  const global = rankCandidates(
    valid.filter((item) => hasTerritory(item, "GLOBAL")),
    { prefLang },
  );
  if (global.length)
    buckets.push({ matchedBy: "global", territory: "GLOBAL", items: global });

  // Priority 4: when no local, preferred, or GLOBAL league channel is playable in this
  // territory, fall back to any other official broadcaster highlight whose regional playback
  // restrictions were verified (excluding unverified RSS fallback rows) and confirmed playable
  // here (e.g., worldwide-unblocked sport tv for Liga Portugal). When IP is unknown, only
  // allow genuinely unrestricted verified videos.
  if (!buckets.length) {
    const verified = valid.filter((item) => item.region_verified !== false);
    const fallbackPool = ipIso ? verified : verified.filter(isUnrestricted);
    const worldwide = rankCandidates(fallbackPool, {
      prefLang,
      preferLanguage: true,
    }).slice(0, MAX_WORLDWIDE_FALLBACKS);
    if (!worldwide.length)
      return { selected: null, options: [], matchedBy: null, territory: null };
    const options = worldwide.map((item) => ({
      ...item,
      matchedTerritory: normalizeIso2(item.territories?.[0]) || null,
    }));
    return {
      selected: options[0],
      options,
      matchedBy: "worldwide",
      territory: null,
    };
  }

  const primary = buckets[0];
  // Deduplicate playable options across the matched buckets in priority order.
  const seen = new Set();
  const options = [];
  for (const bucket of buckets) {
    for (const item of bucket.items) {
      const key = highlightKey(item);
      if (seen.has(key)) continue;
      seen.add(key);
      options.push({ ...item, matchedTerritory: bucket.territory });
    }
  }
  return {
    selected: options[0] || null,
    options,
    matchedBy: primary.matchedBy,
    territory: primary.territory,
  };
}
