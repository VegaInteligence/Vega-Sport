import { cookies, headers } from "next/headers";
import { LANG_COOKIE, LANG_HEADER, resolveLanguage } from "./config.js";
import { loadMessages, translate } from "./engine.js";

/** Resolves the active UI language on the server for App Router metadata and server components. */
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

/** Builds localized App Router page metadata preserving exact canonical URLs. */
export async function localizedPageMetadata(titleKey, canonical, fallbackTitle) {
  const lang = await getServerLanguage();
  try {
    const messages = await loadMessages(lang);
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
