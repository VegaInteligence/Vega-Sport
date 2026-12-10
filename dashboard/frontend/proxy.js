import { NextResponse } from "next/server";
import {
  LANG_ASK_COOKIE,
  LANG_COOKIE,
  LANG_HEADER,
  LANG_SOURCE_HEADER,
  browserLanguage,
  normalizeLanguage,
  resolveLanguage,
} from "./src/i18n/config.js";
import {
  HOME_STATE_COOKIE,
  decodeHomeState,
} from "./src/services/home-bootstrap-preferences.js";

const INTERNAL_PREFIX = "/loc";
const REDIRECT_PASSTHROUGH = new Set(["/calendrier", "/methode"]);
const PUBLIC_ROUTES = new Set([
  "/",
  "/archives",
  "/classement-joueurs",
  "/clubs",
  "/competitions",
  "/compte",
  "/conditions-generales-de-vente",
  "/conditions-utilisation",
  "/confidentialite",
  "/connexion",
  "/joueurs",
  "/joueurs/matchs",
  "/matchs",
  "/nations",
  "/power-ranking",
  "/rapport",
  "/wiki",
]);
const ENTITY_ID_PATTERNS = {
  "/joueurs": /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  "/clubs": /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  "/matchs": /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/,
};

// A competition's and a nation's own page: the directory's view, served from its own static page so its title
// and canonical are its own (src/server/listing-route.jsx). Other ids (a cup of the archives) keep the directory.
const LISTING_ID_PATTERNS = {
  "/competitions": /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  "/nations": /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
};

function parseDefaultHomeCookie(rawCookie) {
  if (!rawCookie) return { custom: false, season: "" };
  const decoded = decodeHomeState(rawCookie);
  if (!decoded || decoded.clientOnly) return { custom: true, season: "" };
  const p = decoded.preferences;
  // `onboardingComplete: true` only changes the home scope when `focus === "all"` (OverviewPage.jsx),
  // which is already caught by `p.focus !== "europe"`. Allowing default-europe onboarded visitors onto
  // the cached ISR home eliminates uncached `home-dynamic` misses for signed-in/returning users.
  const hasPersonal =
    decoded.personalTeams.length > 0 ||
    decoded.personalPlayers.length > 0 ||
    p.favoriteLeagueIds.length > 0 ||
    p.homeCountry !== "" ||
    (p.homePriority && p.homePriority !== "location") ||
    p.defaultSeason !== "" ||
    p.focus !== "europe";
  if (hasPersonal) return { custom: true, season: "" };
  if (decoded.season && !/^\d{4}\/\d{4}$/.test(decoded.season)) {
    return { custom: true, season: "" };
  }
  return { custom: false, season: decoded.season };
}

// What a competition's or a nation's page shows beyond its id (CompetitionsPage, FootballContext, NationPages).
const LISTING_VIEW_PARAMS = ["season", "edition", "view", "team", "nationView"];

// A path segment as text; null when it is not valid percent-encoding (decodeURIComponent throws on « % »).
function decodeSegment(value) {
  try {
    return decodeURIComponent(value);
  } catch {
    return null;
  }
}

function resolveInternalTarget(cleanPath, searchParams, { lang, country, homeCookie, isRsc = false }) {
  if (!PUBLIC_ROUTES.has(cleanPath)) {
    return `${INTERNAL_PREFIX}/${lang}/not-found-page`;
  }
  if (cleanPath === "/") {
    // Client-side soft navigations (`RSC: 1`): serve the build-time static `/home-shell` (~8 KB edge HIT) instead of
    // blocking on uncached SSR/ISR. It brings no server data and waits for the layout's FootballProvider to read the
    // manifest, which a link from the legal pages, the Wiki or a 404 mounts only with the click.
    if (isRsc) return `${INTERNAL_PREFIX}/${lang}/home-shell`;
    const rawFocus = (searchParams.get("focus") || "").trim();
    const rawSeason = (searchParams.get("season") || "").trim();
    const validFocus = !rawFocus || rawFocus === "europe" || rawFocus === "all";
    const validSeason = !rawSeason || /^\d{4}\/\d{4}$/.test(rawSeason);
    const cookieHome = parseDefaultHomeCookie(homeCookie);
    const hasCustomScope =
      cookieHome.custom ||
      Boolean(searchParams.get("league") || searchParams.get("v")) ||
      !validFocus ||
      !validSeason;
    if (hasCustomScope) return `${INTERNAL_PREFIX}/${lang}/home-dynamic`;
    const countryPart = country || "_";
    const canonicalFocus = rawFocus === "europe" ? "" : rawFocus;
    const effectiveSeason = rawSeason || cookieHome.season;
    if (!canonicalFocus && !effectiveSeason) return `${INTERNAL_PREFIX}/${lang}/home/${countryPart}`;
    const seasonPart = effectiveSeason ? effectiveSeason.replace("/", "-") : "_";
    return `${INTERNAL_PREFIX}/${lang}/home/${countryPart}~${canonicalFocus || "_"}~${seasonPart}`;
  }
  const entityPattern = ENTITY_ID_PATTERNS[cleanPath];
  if (entityPattern) {
    const rawId = (searchParams.get("id") || "").trim();
    if (entityPattern.test(rawId)) {
      // Soft-nav entity clicks (`RSC: 1`) hit the build-time static `/s` shell (~35 ms CDN HIT) instead of
      // stalling 1.5-3.5 s on cold per-entity ISR misses (while cold HTML loads & bots keep full `/e/[id]` SSR).
      if (isRsc) return `${INTERNAL_PREFIX}/${lang}${cleanPath}/s`;
      const rawSeason = (searchParams.get("season") || "").trim();
      const validSeason = !rawSeason || /^\d{4}\/\d{4}$/.test(rawSeason);
      if (searchParams.get("v") || !validSeason) {
        return `${INTERNAL_PREFIX}/${lang}${cleanPath}/d`;
      }
      const slug = rawSeason ? `${rawId}~${rawSeason.replace("/", "-")}` : rawId;
      return `${INTERNAL_PREFIX}/${lang}${cleanPath}/e/${slug}`;
    }
    return `${INTERNAL_PREFIX}/${lang}${cleanPath}`;
  }
  const listingPattern = LISTING_ID_PATTERNS[cleanPath];
  if (listingPattern && !isRsc) {
    const rawId = (searchParams.get("id") || "").trim();
    // The id's page is made with the id alone: an address that asks for more keeps the directory's page, which
    // waits for the whole address (drawn for the id first, it showed this season's first tab and fired its reads).
    const asksMore = LISTING_VIEW_PARAMS.some((name) => (searchParams.get(name) || "").trim() !== "");
    if (listingPattern.test(rawId) && !asksMore) return `${INTERNAL_PREFIX}/${lang}${cleanPath}/e/${rawId}`;
  }
  return `${INTERNAL_PREFIX}/${lang}${cleanPath}`;
}

/**
 * Next.js 16 Proxy (#111 / VI-62, edge caching #340 / VI-187):
 *   1. Resolves visitor language (Cookie > browser's Accept-Language > IP country > EN; FR if no IP).
 *   2. Internally rewrites public routes to static/ISR per-locale segments (`/loc/[lang]/...`) so RootLayout
 *      and public pages never call `cookies()`/`headers()`, restoring Vercel Edge Caching (`s-maxage`) while
 *      keeping public URLs, canonical tags, SSR `<html lang>`, and 8-language switching 100% intact.
 *   3. Blocks direct external access to `/loc/*` by redirecting cleanly to the public pathname.
 */
export function proxy(request) {
  const pathname = request.nextUrl?.pathname || "/";
  const cleanPath = pathname === "/" ? "/" : pathname.replace(/\/+$/, "");

  // Never expose internal `/loc/<lang>/...` URLs externally.
  if (cleanPath === INTERNAL_PREFIX || cleanPath.startsWith(`${INTERNAL_PREFIX}/`)) {
    let stripped = cleanPath.replace(/^\/loc(?:\/[a-z]{2})?/, "") || "/";
    const redirectUrl = request.url ? new URL(request.url) : request.nextUrl.clone();
    const entityMatch = stripped.match(/^\/(joueurs|clubs|matchs)\/e\/([^/]+)$/);
    if (entityMatch) {
      stripped = `/${entityMatch[1]}`;
      const [rawId, rawSeason] = (decodeSegment(entityMatch[2]) ?? "").split("~");
      if (rawId) redirectUrl.searchParams.set("id", rawId);
      if (/^\d{4}-\d{4}$/.test(rawSeason || "")) {
        redirectUrl.searchParams.set("season", rawSeason.replace("-", "/"));
      }
    } else if (/^\/(?:competitions|nations)\/e\/[^/]+$/.test(stripped)) {
      const [, section, rawId] = stripped.match(/^\/(competitions|nations)\/e\/([^/]+)$/);
      stripped = `/${section}`;
      const id = decodeSegment(rawId);
      if (id) redirectUrl.searchParams.set("id", id);
    } else if (/^\/(joueurs|clubs|matchs)\/(?:d|s)$/.test(stripped)) {
      stripped = stripped.slice(0, -2);
    } else if (
      /^\/home(?:\/[^/]+)?$/.test(stripped) ||
      stripped === "/home-dynamic" ||
      stripped === "/home-shell" ||
      stripped === "/not-found-page"
    ) {
      stripped = "/";
    }
    redirectUrl.pathname = stripped;
    return NextResponse.redirect(redirectUrl, 307);
  }

  // Let next.config.mjs redirects handle legacy `/calendrier` -> `/matchs` and `/methode` -> `/`.
  if (REDIRECT_PASSTHROUGH.has(cleanPath)) {
    return NextResponse.next();
  }

  const existingCookie = normalizeLanguage(request.cookies.get(LANG_COOKIE)?.value);
  const rawIpCountry =
    request.headers.get("x-vercel-ip-country") ||
    request.headers.get("cf-ipcountry") ||
    "";
  const trimmedCountry = rawIpCountry.trim().toUpperCase();
  const validIpCountry = /^[A-Z]{2}$/.test(trimmedCountry) && !/^(XX|T1)$/.test(trimmedCountry);
  const acceptLanguage = request.headers.get("accept-language") || "";

  // Hosted: the hosting's own request id, or a country header (what a local run and the E2E suites send to stand
  // for it). An address the hosting cannot place may come with no country at all.
  const hosted = Boolean(request.headers.get("x-vercel-id")) || rawIpCountry.trim() !== "";

  const lang = resolveLanguage({
    cookieLanguage: existingCookie,
    ipCountry: rawIpCountry,
    acceptLanguage,
    hosted,
  });
  // The browser's language decides before the country, wherever the request is hosted (src/i18n/config.js).
  const fromBrowser = !existingCookie && hosted && browserLanguage(acceptLanguage) === lang;
  const langSource = existingCookie ? "cookie" : fromBrowser ? "browser" : validIpCountry ? "ip" : "default";

  const isRsc = Boolean(request.headers.get("rsc"));
  const targetPath = resolveInternalTarget(cleanPath, request.nextUrl.searchParams, {
    lang,
    country: validIpCountry ? trimmedCountry : null,
    homeCookie: request.cookies.get(HOME_STATE_COOKIE)?.value || "",
    isRsc,
  });

  // Preserve the exact incoming origin from request.url so Next.js treats this as an internal
  // pathname rewrite even when bound to `--hostname 127.0.0.1` (where request.nextUrl.host may
  // resolve to `localhost` and otherwise trigger an external proxy loop).
  const rewriteUrl = request.url ? new URL(request.url) : request.nextUrl.clone();
  rewriteUrl.pathname = targetPath;

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set(LANG_HEADER, lang);
  requestHeaders.set(LANG_SOURCE_HEADER, langSource);

  const response = NextResponse.rewrite(rewriteUrl, {
    request: { headers: requestHeaders },
  });

  // Persist the resolved language on the first HTML visit that detected it (browser or IP) so later visits keep it.
  if (!existingCookie && (fromBrowser || validIpCountry) && !request.headers.get("rsc")) {
    response.cookies.set(LANG_COOKIE, lang, {
      path: "/",
      maxAge: 31536000,
      sameSite: "lax",
      secure: request.nextUrl?.protocol === "https:",
    });
  }

  // A cookie written before 10 December 2026 came from the address's country alone and lasts a year. The proxy
  // cannot tell it from a choice (the stored copy is the browser's): when the browser asks for another of the 8
  // languages, it says so and the page decides (languageToAdopt). Only where the request is hosted, as for the
  // browser's language above: a local run and the E2E suites keep the cookie they seed.
  const asked = existingCookie && hosted && !isRsc ? browserLanguage(acceptLanguage) : null;
  if (asked && asked !== existingCookie) {
    response.cookies.set(LANG_ASK_COOKIE, asked, {
      path: "/",
      maxAge: 300,
      sameSite: "lax",
      secure: request.nextUrl?.protocol === "https:",
    });
  }

  return response;
}

export const config = {
  matcher: [
    "/((?!api|data|_next/static|_next/image|fonts|i18n|branding|trophies|favicon\\.ico|apple-touch-icon\\.png|site\\.webmanifest|manifest\\.webmanifest|robots\\.txt|sitemap\\.xml).*)",
  ],
};
