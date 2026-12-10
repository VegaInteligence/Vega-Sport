"use client";
import React, { createContext, use, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  DEFAULT_LANGUAGE,
  LANG_ASK_COOKIE,
  LANG_COOKIE,
  LANG_EVENT,
  LANGUAGE_META,
  languageCorrection,
  localeOf,
  normalizeLanguage,
} from "./config.js";
import {
  formatLocaleDate,
  formatLocaleNumber,
  formatLocalePercent,
  formatRegionName,
  loadCoreMessages,
  setActiveLocale,
  translate,
} from "./engine.js";
import frCoreMessages from "./messages-core/fr.js";
import {
  getCachedExtra,
  hasExtraConsumer,
  loadExtraMessages,
  subscribeExtra,
} from "./extra-registry.js";
import {
  getCachedDetails,
  hasDetailsConsumer,
  loadDetails,
  seedDetails,
  subscribeDetails,
  translateDetailFrom,
} from "./details-registry.js";
import { applyLanguage, readStoredLanguage } from "../services/local-preferences.js";
import { preferencesChanged } from "../services/user-preferences.js";

const fallbackContext = {
  lang: DEFAULT_LANGUAGE,
  locale: localeOf(DEFAULT_LANGUAGE),
  meta: LANGUAGE_META[DEFAULT_LANGUAGE],
  messages: frCoreMessages,
  details: null,
  loading: false,
  t: (key, vars) => translate(frCoreMessages, key, vars),
  td: (key, vars) => translateDetailFrom(getCachedDetails(DEFAULT_LANGUAGE), key, vars),
  setLanguage: async () => {},
  formatNumber: (value, options) => formatLocaleNumber(value, DEFAULT_LANGUAGE, options),
  formatPercent: (value, digits) => formatLocalePercent(value, DEFAULT_LANGUAGE, digits),
  formatDate: (value, options) => formatLocaleDate(value, DEFAULT_LANGUAGE, options),
  formatRegion: (iso2) => formatRegionName(iso2, DEFAULT_LANGUAGE),
};

const I18nContext = createContext(fallbackContext);

// The browser has one page: the engine's language is the process's (setActiveLocale). A server renders pages in
// several languages at once and streams them: there the engine (numbers, dates, its t()) reads the language of
// the page being rendered from this context, so the server writes « 84.1 » where the browser will (an English
// page was served « 84,1 »: React #418). Outside a render `use` throws, and the engine falls back to the process.
if (typeof window === "undefined" && !globalThis.__vegaRenderLanguage) {
  globalThis.__vegaRenderLanguage = Object.freeze({
    current() {
      const value = use(I18nContext);
      return value && value !== fallbackContext ? { lang: value.lang, messages: value.messages } : null;
    },
  });
}

function languageCookie(name) {
  if (typeof document === "undefined" || !document.cookie) return null;
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${escaped}=([^;]+)`));
  if (!match) return null;
  try {
    return normalizeLanguage(decodeURIComponent(match[1]));
  } catch {
    return normalizeLanguage(match[1]);
  }
}

function hasValidLanguageCookie() {
  return Boolean(languageCookie(LANG_COOKIE));
}

// The language the proxy says the browser asks for (vega.lang.ask), read once: the note is dropped with the read.
function takeAskedLanguage() {
  const asked = languageCookie(LANG_ASK_COOKIE);
  if (asked) {
    try {
      document.cookie = `${LANG_ASK_COOKIE}=; Path=/; Max-Age=0; SameSite=Lax`;
    } catch {}
  }
  return asked;
}

// Whether this document is itself a reload: such a page is never asked again by the code.
function documentWasReloaded() {
  try {
    return window.performance?.getEntriesByType?.("navigation")?.[0]?.type === "reload";
  } catch {
    return false;
  }
}

// Whether a choice of language can be kept here: where it cannot (storage refused), a cookie says nothing about
// who wrote it, and it is left alone.
function storageKeepsLanguage() {
  try {
    const probe = "statarena.language.probe";
    window.localStorage.setItem(probe, "1");
    window.localStorage.removeItem(probe);
    return true;
  } catch {
    return false;
  }
}

export function I18nProvider({
  initialLang = DEFAULT_LANGUAGE,
  initialSource = "default",
  initialMessages = frCoreMessages,
  initialDetails = null,
  children,
}) {
  const safeInitial = normalizeLanguage(initialLang) || DEFAULT_LANGUAGE;
  const switchSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const [state, setState] = useState(() => {
    const msgs = initialMessages || frCoreMessages;
    if (typeof window !== "undefined") setActiveLocale(safeInitial, msgs);
    if (initialDetails) seedDetails(safeInitial, initialDetails, { silent: true });
    return {
      lang: safeInitial,
      messages: msgs,
      extra: getCachedExtra(safeInitial),
      details: initialDetails || getCachedDetails(safeInitial),
      loading: false,
    };
  });

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Re-sync when a detail route chunk registers detailsFr or seeds/loads non-FR details.
  useEffect(() => {
    const syncDetails = () => {
      const next = getCachedDetails(state.lang);
      if (next && next !== state.details) {
        setState((prev) =>
          prev.lang === state.lang && prev.details !== next
            ? { ...prev, details: next }
            : prev,
        );
      } else if (state.lang !== DEFAULT_LANGUAGE && hasDetailsConsumer() && !next) {
        void loadDetails(state.lang);
      }
    };
    syncDetails();
    return subscribeDetails(syncDetails);
  }, [state.lang, state.details]);

  // Re-sync when a route-only chunk registers extra translations (account/auth/onboarding/fantasy).
  useEffect(() => {
    const syncExtra = () => {
      const next = getCachedExtra(state.lang);
      if (next && next !== state.extra) {
        setState((prev) =>
          prev.lang === state.lang && prev.extra !== next
            ? { ...prev, extra: next }
            : prev,
        );
      } else if (state.lang !== DEFAULT_LANGUAGE && hasExtraConsumer() && !next) {
        void loadExtraMessages(state.lang);
      }
    };
    syncExtra();
    return subscribeExtra(syncExtra);
  }, [state.lang, state.extra]);

  const switchTo = useCallback(async (nextLang, { persist = true, notifySync = true } = {}) => {
    const normalized = normalizeLanguage(nextLang);
    if (!normalized) return;
    const seq = ++switchSeqRef.current;
    setState((prev) => (prev.lang === normalized ? prev : { ...prev, loading: true }));
    const needDetails = hasDetailsConsumer();
    const needExtra = hasExtraConsumer();
    const [messages, extra, details] = await Promise.all([
      loadCoreMessages(normalized),
      needExtra ? loadExtraMessages(normalized) : Promise.resolve(getCachedExtra(normalized)),
      needDetails ? loadDetails(normalized) : Promise.resolve(getCachedDetails(normalized)),
    ]);
    if (!mountedRef.current || seq !== switchSeqRef.current) return;
    setActiveLocale(normalized, messages);
    if (persist) applyLanguage(normalized, { emit: false });
    else if (typeof document !== "undefined") document.documentElement.lang = normalized;
    setState({
      lang: normalized,
      messages,
      extra: extra || getCachedExtra(normalized),
      details: details || getCachedDetails(normalized),
      loading: false,
    });
    if (notifySync) preferencesChanged();
  }, []);

  // The page's language against what this browser keeps (config.js, languageCorrection): a stored choice whose
  // cookie was lost comes back, and a cookie nobody chose gives way to the language the proxy says the browser
  // asks for. Where the page was served by a cookie, the cookie is rewritten and the page asked again, once:
  // switching in place while it still hydrates raised React #418 one load in two (tests/e2e/i18n.e2e.mjs, L4).
  // Otherwise the stored choice is applied in place, deferred past SSR streaming and Suspense hydration.
  useEffect(() => {
    const stored = readStoredLanguage();
    const asked = takeAskedLanguage();
    const target = languageCorrection({ current: safeInitial, stored, asked, canStore: storageKeepsLanguage() });
    if (!target) return undefined;
    if (hasValidLanguageCookie() && !documentWasReloaded()) {
      // A stored choice comes back whole. An adoption is not a choice: only the cookie is written, so the
      // browser is followed again if its language changes (an adoption stored as a choice never was).
      applyLanguage(target, { emit: false, store: Boolean(stored) });
      // Asked again only when what was written reads back: no second reload can follow.
      const kept = languageCookie(LANG_COOKIE) === target && (!stored || readStoredLanguage() === target);
      if (kept) {
        window.location.reload();
        return undefined;
      }
    }
    // A language that is not a stored choice and could not be kept is not shown either.
    if (!stored) {
      if (document.documentElement.lang !== safeInitial) document.documentElement.lang = safeInitial;
      return undefined;
    }
    let cancelled = false;
    let raf1 = 0;
    let raf2 = 0;
    const run = () => {
      raf1 = requestAnimationFrame(() => {
        raf2 = requestAnimationFrame(() => {
          if (!cancelled) void switchTo(stored, { persist: true, notifySync: false });
        });
      });
    };
    if (document.readyState === "loading") {
      window.addEventListener("DOMContentLoaded", run, { once: true });
    } else {
      run();
    }
    return () => {
      cancelled = true;
      window.removeEventListener("DOMContentLoaded", run);
      cancelAnimationFrame(raf1);
      cancelAnimationFrame(raf2);
    };
    // Only reconcile once against the initial SSR state.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    setActiveLocale(state.lang, state.messages);
    if (typeof document !== "undefined" && document.documentElement.lang !== state.lang) {
      document.documentElement.lang = state.lang;
    }
  }, [state.lang, state.messages]);

  // Listen for external language updates (e.g. signed-in account preferences loaded by PreferencesSync).
  useEffect(() => {
    const onLanguageEvent = (event) => {
      const incoming = normalizeLanguage(event?.detail);
      if (incoming && incoming !== state.lang) {
        void switchTo(incoming, { persist: false, notifySync: false });
      }
    };
    window.addEventListener(LANG_EVENT, onLanguageEvent);
    return () => window.removeEventListener(LANG_EVENT, onLanguageEvent);
  }, [state.lang, switchTo]);

  const setLanguage = useCallback(
    (nextLang) => switchTo(nextLang, { persist: true, notifySync: true }),
    [switchTo],
  );

  const value = useMemo(() => {
    const lang = state.lang;
    const locale = localeOf(lang);
    const activeExtra = state.extra || getCachedExtra(lang);
    const activeMessages = activeExtra ? { ...state.messages, ...activeExtra } : state.messages;
    const activeDetails = state.details || getCachedDetails(lang);
    return {
      lang,
      locale,
      meta: LANGUAGE_META[lang],
      messages: activeMessages,
      details: activeDetails,
      loading: state.loading,
      t: (key, vars) => translate(activeMessages, key, vars, lang),
      td: (key, vars) => translateDetailFrom(state.details || getCachedDetails(lang), key, vars),
      setLanguage,
      formatNumber: (v, options) => formatLocaleNumber(v, lang, options),
      formatPercent: (v, digits) => formatLocalePercent(v, lang, digits),
      formatDate: (v, options) => formatLocaleDate(v, lang, options),
      formatRegion: (iso2) => formatRegionName(iso2, lang),
    };
  }, [state, setLanguage]);

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n() {
  return useContext(I18nContext);
}
