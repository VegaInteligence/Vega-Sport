"use client";
// Route-only i18n pack activator for account, auth, onboarding, and fantasy screens (OPT-5B).
// Statically registers FR fallback on those route chunks only (0 bytes on root/home/directory bundles)
// and dynamically loads the active non-FR locale's extra pack when needed.
import { useEffect } from "react";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "./config.js";
import frExtra from "./messages-extra/fr.js";
import {
  getCachedExtra,
  loadExtraMessages,
  markExtraConsumer,
  registerFallbackExtra,
  seedExtraMessages,
} from "./extra-registry.js";
import { useI18n } from "./I18nProvider.jsx";

registerFallbackExtra(frExtra, { silent: true });

export function useI18nExtra() {
  const { lang } = useI18n();
  markExtraConsumer();
  useEffect(() => {
    const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
    if (code !== DEFAULT_LANGUAGE && !getCachedExtra(code)) {
      void loadExtraMessages(code);
    }
  }, [lang]);
}

/** Synchronously seeds SSR-loaded extra messages on non-FR route pages (/compte, /connexion). */
export function I18nExtraSeed({ lang, messages }) {
  if (lang && messages) {
    seedExtraMessages(lang, messages, { silent: true });
  }
  useI18nExtra();
  return null;
}
