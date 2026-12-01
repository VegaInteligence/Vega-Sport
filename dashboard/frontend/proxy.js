import { NextResponse } from "next/server";
import {
  LANG_COOKIE,
  LANG_HEADER,
  LANG_SOURCE_HEADER,
  normalizeLanguage,
  resolveLanguage,
} from "./src/i18n/config.js";
import { HOME_STATE_COOKIE } from "./src/services/home-bootstrap-preferences.js";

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
]);
const ENTITY_ID_PATTERNS = {
  "/joueurs": /^p_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  "/clubs": /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  "/matchs": /^m_(?:[A-Za-z0-9]{6}|v\d{7})$/,
};

function resolveInternalTarget(cleanPath, searchParams, { lang, country, hasHomeCookie }) {
  if (!PUBLIC_ROUTES.has(cleanPath)) {
    return `${INTERNAL_PREFIX}/${lang}/not-found-page`;
  }
  if (cleanPath === "/") {
    const hasCustomScope =
      hasHomeCookie ||
      Boolean(
        searchParams.get("season") ||
          searchParams.get("league") ||
          searchParams.get("focus") ||
          searchParams.get("v"),
      );
    if (hasCustomScope) return `${INTERNAL_PREFIX}/${lang}/home-dynamic`;
    return `${INTERNAL_PREFIX}/${lang}/home/${country || "_"}`;
  }
  const entityPattern = ENTITY_ID_PATTERNS[cleanPath];
  if (entityPattern) {
    const rawId = (searchParams.get("id") || "").trim();
    if (entityPattern.test(rawId)) {
      const hasDynamicOverride = Boolean(searchParams.get("season") || searchParams.get("v"));
      return hasDynamicOverride
        ? `${INTERNAL_PREFIX}/${lang}${cleanPath}/d`
        : `${INTERNAL_PREFIX}/${lang}${cleanPath}/e/${rawId}`;
    }
    return `${INTERNAL_PREFIX}/${lang}${cleanPath}`;
  }
  return `${INTERNAL_PREFIX}/${lang}${cleanPath}`;
}

/**
 * Next.js 16 Proxy (#111 / VI-62, edge caching #340 / VI-187):
 *   1. Resolves visitor language (Cookie > IP country + BE/CH/CA Accept-Language tie-break > EN; FR if no IP).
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
    const redirectUrl = request.nextUrl.clone();
    const entityMatch = stripped.match(/^\/(joueurs|clubs|matchs)\/e\/([^/]+)$/);
    if (entityMatch) {
      stripped = `/${entityMatch[1]}`;
      redirectUrl.searchParams.set("id", entityMatch[2]);
    } else if (/^\/(joueurs|clubs|matchs)\/d$/.test(stripped)) {
      stripped = stripped.slice(0, -2);
    } else if (/^\/home(?:\/[^/]+)?$/.test(stripped) || stripped === "/home-dynamic") {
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

  const lang = resolveLanguage({
    cookieLanguage: existingCookie,
    ipCountry: rawIpCountry,
    acceptLanguage,
  });
  const langSource = existingCookie ? "cookie" : validIpCountry ? "ip" : "default";

  const targetPath = resolveInternalTarget(cleanPath, request.nextUrl.searchParams, {
    lang,
    country: validIpCountry ? trimmedCountry : null,
    hasHomeCookie: Boolean(request.cookies.get(HOME_STATE_COOKIE)?.value),
  });

  const rewriteUrl = request.nextUrl.clone();
  rewriteUrl.pathname = targetPath;

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set(LANG_HEADER, lang);
  requestHeaders.set(LANG_SOURCE_HEADER, langSource);

  const response = NextResponse.rewrite(rewriteUrl, {
    request: { headers: requestHeaders },
  });

  // Persist the resolved language on first IP-detected HTML visit so later visits keep it.
  if (!existingCookie && validIpCountry && !request.headers.get("rsc")) {
    response.cookies.set(LANG_COOKIE, lang, {
      path: "/",
      maxAge: 31536000,
      sameSite: "lax",
      secure: request.nextUrl?.protocol === "https:",
    });
  }

  return response;
}

export const config = {
  matcher: [
    "/((?!api|_next/static|_next/image|fonts|i18n|branding|trophies|favicon\\.ico|apple-touch-icon\\.png|site\\.webmanifest|robots\\.txt|sitemap\\.xml).*)",
  ],
};
