import { NextResponse } from "next/server";
import {
  LANG_COOKIE,
  LANG_HEADER,
  LANG_SOURCE_HEADER,
  normalizeLanguage,
  resolveLanguage,
} from "./src/i18n/config.js";

/**
 * Next.js 16 Proxy (#111 / VI-62):
 *   1. If the visitor already has a valid `vega.lang` cookie, preserve it unchanged regardless of IP/country.
 *   2. Otherwise resolve from IP country (`x-vercel-ip-country` / `cf-ipcountry`, with `Accept-Language` tie-break
 *      for BE/CH/CA; countries outside the 8 languages -> EN; absent IP header -> FR).
 *   3. Forward `x-vega-lang` and `x-vega-lang-source` to SSR RootLayout and persist `vega.lang` when resolved
 *      from an IP header so later visits from another IP keep the remembered language.
 */
export function proxy(request) {
  const existingCookie = normalizeLanguage(request.cookies.get(LANG_COOKIE)?.value);
  const ipCountry =
    request.headers.get("x-vercel-ip-country") ||
    request.headers.get("cf-ipcountry") ||
    "";
  const acceptLanguage = request.headers.get("accept-language") || "";
  const validIpCountry = /^[A-Za-z]{2}$/.test(ipCountry.trim()) && !/^(XX|T1)$/i.test(ipCountry.trim());

  const lang = resolveLanguage({
    cookieLanguage: existingCookie,
    ipCountry,
    acceptLanguage,
  });
  const langSource = existingCookie ? "cookie" : validIpCountry ? "ip" : "default";

  const requestHeaders = new Headers(request.headers);
  requestHeaders.set(LANG_HEADER, lang);
  requestHeaders.set(LANG_SOURCE_HEADER, langSource);

  const response = NextResponse.next({
    request: { headers: requestHeaders },
  });

  // Persist the resolved language in a visitor cookie on first IP-detected visit so moving to another IP keeps it.
  if (!existingCookie && validIpCountry) {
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
