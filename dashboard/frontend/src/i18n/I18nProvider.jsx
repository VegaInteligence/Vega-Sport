"use client";
import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import {
  DEFAULT_LANGUAGE,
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
import { applyLanguage } from "../services/local-preferences.js";
import { preferencesChanged } from "../services/user-preferences.js";

const fallbackContext = {
  lang: DEFAULT_LANGUAGE,
  locale: localeOf(DEFAULT_LANGUAGE),
  meta: LANGUAGE_META[DEFAULT_LANGUAGE],
  messages: frMessages,
  loading: false,
  t: (key, vars) => translate(frMessages, key, vars),
  setLanguage: async () => {},
  formatNumber: (value, options) => formatLocaleNumber(value, DEFAULT_LANGUAGE, options),
  formatPercent: (value, digits) => formatLocalePercent(value, DEFAULT_LANGUAGE, digits),
  formatDate: (value, options) => formatLocaleDate(value, DEFAULT_LANGUAGE, options),
  formatRegion: (iso2) => formatRegionName(iso2, DEFAULT_LANGUAGE),
};

const I18nContext = createContext(fallbackContext);

export function I18nProvider({ initialLang = DEFAULT_LANGUAGE, initialMessages = frMessages, children }) {
  const safeInitial = normalizeLanguage(initialLang) || DEFAULT_LANGUAGE;
  const [state, setState] = useState(() => {
    setActiveLocale(safeInitial, initialMessages || frMessages);
    return { lang: safeInitial, messages: initialMessages || frMessages, loading: false };
  });

  const switchTo = useCallback(async (nextLang, { persist = true, notifySync = true } = {}) => {
    const normalized = normalizeLanguage(nextLang);
    if (!normalized) return;
    setState((prev) => (prev.lang === normalized ? prev : { ...prev, loading: true }));
    const messages = await loadMessages(normalized);
    setActiveLocale(normalized, messages);
    if (persist) applyLanguage(normalized, { emit: false });
    else if (typeof document !== "undefined") document.documentElement.lang = normalized;
    setState({ lang: normalized, messages, loading: false });
    if (notifySync) preferencesChanged();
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
    return {
      lang,
      locale,
      meta: LANGUAGE_META[lang],
      messages: state.messages,
      loading: state.loading,
      t: (key, vars) => translate(state.messages, key, vars),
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
