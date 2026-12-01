"use client";
import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import {
  DEFAULT_LANGUAGE,
  LANG_COOKIE,
  LANG_EVENT,
  LANGUAGE_META,
  localeOf,
  normalizeLanguage,
} from "./config.js";
import {
  formatLocaleDate,
  formatLocaleNumber,
  formatLocalePercent,
  formatRegionName,
  loadMessages,
  setActiveLocale,
  translate,
} from "./engine.js";
import frMessages from "./messages/fr.js";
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
  messages: frMessages,
  details: null,
  loading: false,
  t: (key, vars) => translate(frMessages, key, vars),
  td: (key, vars) => translateDetailFrom(getCachedDetails(DEFAULT_LANGUAGE), key, vars),
  setLanguage: async () => {},
  formatNumber: (value, options) => formatLocaleNumber(value, DEFAULT_LANGUAGE, options),
  formatPercent: (value, digits) => formatLocalePercent(value, DEFAULT_LANGUAGE, digits),
  formatDate: (value, options) => formatLocaleDate(value, DEFAULT_LANGUAGE, options),
  formatRegion: (iso2) => formatRegionName(iso2, DEFAULT_LANGUAGE),
};

const I18nContext = createContext(fallbackContext);

function hasValidLanguageCookie() {
  if (typeof document === "undefined" || !document.cookie) return false;
  const escaped = LANG_COOKIE.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|;\\s*)${escaped}=([^;]+)`));
  if (!match) return false;
  try {
    return Boolean(normalizeLanguage(decodeURIComponent(match[1])));
  } catch {
    return Boolean(normalizeLanguage(match[1]));
  }
}

export function I18nProvider({
  initialLang = DEFAULT_LANGUAGE,
  initialSource = "default",
  initialMessages = frMessages,
  initialDetails = null,
  children,
}) {
  const safeInitial = normalizeLanguage(initialLang) || DEFAULT_LANGUAGE;
  const switchSeqRef = useRef(0);
  const mountedRef = useRef(true);
  const [state, setState] = useState(() => {
    const msgs = initialMessages || frMessages;
    if (typeof window !== "undefined") setActiveLocale(safeInitial, msgs);
    if (initialDetails) seedDetails(safeInitial, initialDetails, { silent: true });
    return {
      lang: safeInitial,
      messages: msgs,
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

  const switchTo = useCallback(async (nextLang, { persist = true, notifySync = true } = {}) => {
    const normalized = normalizeLanguage(nextLang);
    if (!normalized) return;
    const seq = ++switchSeqRef.current;
    setState((prev) => (prev.lang === normalized ? prev : { ...prev, loading: true }));
    const needDetails = hasDetailsConsumer();
    const [messages, details] = await Promise.all([
      loadMessages(normalized),
      needDetails ? loadDetails(normalized) : Promise.resolve(getCachedDetails(normalized)),
    ]);
    if (!mountedRef.current || seq !== switchSeqRef.current) return;
    setActiveLocale(normalized, messages);
    if (persist) applyLanguage(normalized, { emit: false });
    else if (typeof document !== "undefined") document.documentElement.lang = normalized;
    setState({ lang: normalized, messages, details: details || getCachedDetails(normalized), loading: false });
    if (notifySync) preferencesChanged();
  }, []);

  // Reconcile stored visitor choice from localStorage when no vega.lang cookie accompanied the request
  // (e.g. cookie expired or cleared), deferred past SSR streaming & Suspense hydration to avoid mismatch.
  useEffect(() => {
    if (initialSource === "cookie" || hasValidLanguageCookie()) return undefined;
    const stored = readStoredLanguage();
    if (!stored || stored === safeInitial) return undefined;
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
    const activeDetails = state.details || getCachedDetails(lang);
    return {
      lang,
      locale,
      meta: LANGUAGE_META[lang],
      messages: state.messages,
      details: activeDetails,
      loading: state.loading,
      t: (key, vars) => translate(state.messages, key, vars),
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
