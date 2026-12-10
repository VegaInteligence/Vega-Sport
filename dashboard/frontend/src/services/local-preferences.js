// The synced values kept outside the stores (#69, #111, user-preferences.js): the theme, the language, and the
// competition /competitions opens on. Read and written here so the UI controls and account sync share one path.
import { PREFERRED_COMPETITION_KEY } from "./competition-standings.js";
import {
  LANG_COOKIE,
  LANG_EVENT,
  LANG_STORAGE_KEY,
  normalizeLanguage,
} from "../i18n/config.js";
import { cleanFantasyLinks } from "./fantasy-leagues.js";
import { cleanNotificationPrefs } from "./user-preferences.js";

export const THEME_KEY = "statarena.theme";
/** Fired on window when the theme is set from elsewhere than the toggle (the account's contract). */
export const THEME_EVENT = "vega:theme";
export const FANTASY_KEY = "vega.fantasy.v1";
export const FANTASY_EVENT = "vega:fantasy";
export const NOTIFICATIONS_KEY = "vega.notifications.v1";
export const NOTIFICATIONS_EVENT = "vega:notifications";
export const DEVICE_PUSH_KEY = "vega.device.push.v1";
export const DEVICE_PUSH_EVENT = "vega:device-push";
export { LANG_COOKIE, LANG_EVENT, LANG_STORAGE_KEY };

const CHOICES = ["light", "dark", "system"];
const THEME_COLORS = { dark: "#0E0F12", light: "#F6F8FB" };

/** "light" | "dark" | "system" (follow the computer) chosen in the account's settings, else null: not chosen, the
 *  computer's theme is shown (app/layout.jsx; § 76.2). */
export function readTheme() {
  try {
    const saved = window.localStorage.getItem(THEME_KEY);
    return CHOICES.includes(saved) ? saved : null;
  } catch {
    return null;
  }
}

/** In-memory choice kept on window so React document recreation preserves it even when storage is refused (#113). */
function readMemoryTheme() {
  try {
    const remembered = window.__vegaThemeChoice;
    return CHOICES.includes(remembered) ? remembered : null;
  } catch {
    return null;
  }
}

/** The theme a choice shows: light or dark as chosen, else the computer's. */
export function shownTheme(theme) {
  if (theme === "light" || theme === "dark") return theme;
  try {
    return window.matchMedia("(prefers-color-scheme: light)").matches
      ? "light"
      : "dark";
  } catch {
    return "dark";
  }
}

/** Shows and keeps a theme; "system" and null show the computer's (null forgets the choice). */
export function applyTheme(theme) {
  const root = document.documentElement,
    next = shownTheme(theme);
  // Hover transitions on buttons, fields and cards would otherwise fade
  // those elements into the new theme after everything else: switch with
  // transitions off, then restore them once the new colours are painted.
  if (root.dataset.theme !== next) {
    root.setAttribute("data-theme-switching", "");
    root.dataset.theme = next;
    void document.body.offsetHeight;
    requestAnimationFrame(() =>
      requestAnimationFrame(() => root.removeAttribute("data-theme-switching")),
    );
  }
  // Remember in-memory before storage (which a browser may refuse) so document recreation keeps the choice (#113).
  try {
    window.__vegaThemeChoice = CHOICES.includes(theme) ? theme : null;
  } catch {}
  // Before the storage, which a browser may refuse: the icon and the browser's colour follow
  // the theme shown. Both tags are the theme script's (app/layout.jsx), not React's.
  window.__vegaSetFavicon?.(next);
  window.__vegaSetThemeColor?.(next);
  try {
    if (CHOICES.includes(theme)) localStorage.setItem(THEME_KEY, theme);
    else localStorage.removeItem(THEME_KEY);
  } catch {}
  window.dispatchEvent(new CustomEvent(THEME_EVENT, { detail: next }));
}

/** Restores data-theme, link#vega-icon and meta#vega-theme-color if React recreated the document (#113).
 *  Idempotent no-op when the attribute and both head tags already match the visitor's theme. */
export function restoreTheme() {
  if (typeof window === "undefined" || typeof document === "undefined") return "dark";
  const next = shownTheme(readTheme() ?? readMemoryTheme());
  const root = document.documentElement;
  if (root.dataset.theme !== next) root.dataset.theme = next;
  const icon = document.getElementById("vega-icon");
  const iconHref = icon?.getAttribute?.("href") ?? icon?.href ?? "";
  if (!icon || !iconHref.includes(`/icon-${next}.svg`)) {
    window.__vegaSetFavicon?.(next);
  }
  const meta = document.getElementById("vega-theme-color");
  const metaContent = (meta?.getAttribute?.("content") ?? meta?.content ?? "").trim().toUpperCase();
  if (!meta || metaContent !== THEME_COLORS[next]) {
    window.__vegaSetThemeColor?.(next);
  }
  return next;
}

export function readPreferredCompetition() {
  try {
    return window.localStorage.getItem(PREFERRED_COMPETITION_KEY) || null;
  } catch {
    return null;
  }
}

/** Keeps the competition /competitions opens on; null forgets it. Read by the page when it opens. */
export function writePreferredCompetition(id) {
  try {
    if (id) window.localStorage.setItem(PREFERRED_COMPETITION_KEY, id);
    else window.localStorage.removeItem(PREFERRED_COMPETITION_KEY);
  } catch {}
}

function readCookieLanguage() {
  try {
    const raw = typeof document !== "undefined" ? document.cookie || "" : "";
    for (const part of raw.split(";")) {
      const idx = part.indexOf("=");
      if (idx === -1) continue;
      if (part.slice(0, idx).trim() === LANG_COOKIE) {
        return normalizeLanguage(decodeURIComponent(part.slice(idx + 1).trim()));
      }
    }
  } catch {}
  return null;
}

/** Visitor language persisted in localStorage (survives expired/cleared cookies), or null. */
export function readStoredLanguage() {
  try {
    return normalizeLanguage(window.localStorage.getItem(LANG_STORAGE_KEY));
  } catch {
    return null;
  }
}

/** Persisted visitor language (cookie first so SSR & client agree, then localStorage), or null if none stored. */
export function readLanguage() {
  const fromCookie = readCookieLanguage();
  if (fromCookie) return fromCookie;
  return readStoredLanguage();
}

/** Persists the visitor's language in cookie + localStorage (kept across IP/country changes) and notifies listeners. */
/** A language for this browser: the cookie the proxy reads, and (`store`) its stored copy, which marks a choice
 *  (I18nProvider, languageCorrection). `store: false` writes only the cookie: the page adopting the language the
 *  browser asks for, which is not a choice. */
export function applyLanguage(lang, { emit = true, store = true } = {}) {
  const normalized = normalizeLanguage(lang);
  if (!normalized) return null;
  if (typeof document !== "undefined") {
    document.documentElement.lang = normalized;
    try {
      const secure = typeof window !== "undefined" && window.location?.protocol === "https:" ? "; Secure" : "";
      document.cookie = `${LANG_COOKIE}=${normalized}; Path=/; Max-Age=31536000; SameSite=Lax${secure}`;
    } catch {}
  }
  if (store) {
    try {
      window.localStorage.setItem(LANG_STORAGE_KEY, normalized);
    } catch {
      // The copy could not be written: an older one must not stay, it would be taken for the choice on the next
      // page and bring the former language back (I18nProvider, languageCorrection). One already right stays.
      try {
        if (window.localStorage.getItem(LANG_STORAGE_KEY) !== normalized) window.localStorage.removeItem(LANG_STORAGE_KEY);
      } catch {}
    }
  }
  if (emit && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(LANG_EVENT, { detail: normalized }));
  }
  return normalized;
}

/** Synced fantasy league links ({ fpl: "21918", ... }) kept locally alongside other synced preferences, or null. */
export function readFantasyLinks() {
  try {
    const raw = window.localStorage.getItem(FANTASY_KEY);
    return raw ? cleanFantasyLinks(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

export function writeFantasyLinks(links, { emit = true } = {}) {
  const clean = cleanFantasyLinks(links);
  try {
    if (clean) window.localStorage.setItem(FANTASY_KEY, JSON.stringify(clean));
    else window.localStorage.removeItem(FANTASY_KEY);
  } catch {}
  if (emit && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(FANTASY_EVENT, { detail: clean }));
  }
  return clean;
}

/** Synced notification channel preferences, or null when not customised yet. */
export function readNotificationPrefs() {
  try {
    const raw = window.localStorage.getItem(NOTIFICATIONS_KEY);
    return raw ? cleanNotificationPrefs(JSON.parse(raw)) : null;
  } catch {
    return null;
  }
}

export function writeNotificationPrefs(prefs, { emit = true } = {}) {
  const clean = cleanNotificationPrefs(prefs);
  try {
    if (clean) window.localStorage.setItem(NOTIFICATIONS_KEY, JSON.stringify(clean));
    else window.localStorage.removeItem(NOTIFICATIONS_KEY);
  } catch {}
  if (emit && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(NOTIFICATIONS_EVENT, { detail: clean }));
  }
  return clean;
}

/** Device-local push toggle (never synced across devices). */
export function readDevicePush() {
  try {
    return window.localStorage.getItem(DEVICE_PUSH_KEY) === "1";
  } catch {
    return false;
  }
}

export function writeDevicePush(enabled, { emit = true } = {}) {
  const next = Boolean(enabled);
  try {
    if (next) window.localStorage.setItem(DEVICE_PUSH_KEY, "1");
    else window.localStorage.removeItem(DEVICE_PUSH_KEY);
  } catch {}
  if (emit && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent(DEVICE_PUSH_EVENT, { detail: next }));
  }
  return next;
}
