import { cookies, headers } from "next/headers";
import { LANG_COOKIE, LANG_HEADER, normalizeLanguage, resolveLanguage } from "./config.js";
import { translate } from "./engine.js";
import { loadServerMessages } from "./server-messages.js";

/** Resolves the active UI language on the server for dynamic App Router routes. */
export async function getServerLanguage() {
  try {
    const [cookieStore, headerStore] = await Promise.all([cookies(), headers()]);
    return resolveLanguage({
      cookieLanguage:
        headerStore.get(LANG_HEADER) || cookieStore.get(LANG_COOKIE)?.value || null,
      ipCountry:
        headerStore.get("x-vercel-ip-country") || headerStore.get("cf-ipcountry") || null,
      acceptLanguage: headerStore.get("accept-language") || "",
    });
  } catch {
    return "fr";
  }
}

/** Builds localized App Router page metadata preserving exact canonical URLs.
 *  When `explicitLang` is passed (from static `[lang]` params), never calls cookies()/headers(). */
export async function localizedPageMetadata(titleKey, canonical, fallbackTitle, explicitLang = null) {
  const lang = normalizeLanguage(explicitLang) || (await getServerLanguage());
  try {
    const messages = await loadServerMessages(lang);
    return {
      title: translate(messages, titleKey),
      alternates: { canonical },
    };
  } catch {
    return {
      title: fallbackTitle || titleKey,
      alternates: { canonical },
    };
  }
}
