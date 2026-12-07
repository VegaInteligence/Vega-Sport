"use client";
/**
 * Shared broadcast country hook for the match page.
 *
 * Priority:
 *   1. Session inline override chosen from the match page country menu.
 *   2. Saved user preference (`preferences.homeCountry`, excluding "none").
 *   3. Hosting-detected country (`bootstrap.visitorCountry` -> localStorage cache -> `/api/visitor-country`).
 *   4. Browser locale region (`navigator.languages`).
 *   5. Active UI language fallback (`LANGUAGE_DEFAULT_COUNTRY[lang]`).
 *
 * Uses `useSyncExternalStore` so the scoreboard strip and the Avant-match / Live
 * broadcast card stay synchronized instantaneously without hydration drift.
 */
import { useEffect, useState, useSyncExternalStore } from "react";
import { useFootball } from "./FootballContext.jsx";
import { useI18n } from "../i18n/I18nProvider.jsx";
import { useResourceBootstrap } from "../services/resource-bootstrap.js";
import { localeCountry } from "../services/competition-standings.js";
import {
  fetchVisitorCountry,
  readCachedVisitorCountry,
  writeCachedVisitorCountry,
} from "../services/visitor-country.js";
import {
  LANGUAGE_DEFAULT_COUNTRY,
  normalizeBroadcastCountry,
} from "../services/broadcaster-helpers.js";

const OVERRIDE_STORAGE_KEY = "vega:broadcast-country";
const listeners = new Set();
let cachedOverride;

function readOverride() {
  if (cachedOverride !== undefined) return cachedOverride;
  if (typeof window === "undefined") return null;
  try {
    const raw = window.sessionStorage.getItem(OVERRIDE_STORAGE_KEY);
    cachedOverride = normalizeBroadcastCountry(raw);
  } catch {
    cachedOverride = null;
  }
  return cachedOverride;
}

function subscribeOverride(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function setBroadcastCountryOverride(code) {
  const normalized = normalizeBroadcastCountry(code);
  cachedOverride = normalized;
  if (typeof window !== "undefined") {
    try {
      if (normalized) window.sessionStorage.setItem(OVERRIDE_STORAGE_KEY, normalized);
      else window.sessionStorage.removeItem(OVERRIDE_STORAGE_KEY);
    } catch {}
  }
  for (const listener of listeners) listener();
}

export function clearBroadcastCountryOverride() {
  setBroadcastCountryOverride(null);
}

export default function useBroadcastCountry() {
  const f = useFootball();
  const { lang } = useI18n();
  const bootstrap = useResourceBootstrap();

  const override = useSyncExternalStore(
    subscribeOverride,
    readOverride,
    () => null,
  );

  const prefCountry = normalizeBroadcastCountry(f?.preferences?.homeCountry);
  const bootstrapCountry = normalizeBroadcastCountry(bootstrap?.visitorCountry);
  const [detected, setDetected] = useState(() => bootstrapCountry);
  const [browserCountry, setBrowserCountry] = useState(null);

  useEffect(() => {
    if (bootstrap?.visitorCountry) {
      writeCachedVisitorCountry(bootstrap.visitorCountry);
      const norm = normalizeBroadcastCountry(bootstrap.visitorCountry);
      if (norm) setDetected(norm);
    }
  }, [bootstrap?.visitorCountry]);

  useEffect(() => {
    if (typeof navigator !== "undefined" && navigator.languages?.length) {
      const region = localeCountry(navigator.languages);
      const norm = normalizeBroadcastCountry(region);
      if (norm) setBrowserCountry(norm);
    }
  }, []);

  useEffect(() => {
    if (prefCountry || detected) return undefined;
    const cached = readCachedVisitorCountry();
    if (cached.country && cached.fresh) {
      const norm = normalizeBroadcastCountry(cached.country);
      if (norm) {
        setDetected(norm);
        return undefined;
      }
    }
    const controller = new AbortController();
    fetchVisitorCountry({ signal: controller.signal }).then((iso) => {
      if (controller.signal.aborted) return;
      const norm = normalizeBroadcastCountry(iso);
      if (norm) setDetected(norm);
    });
    return () => controller.abort();
  }, [prefCountry, detected]);

  const fallbackCountry = LANGUAGE_DEFAULT_COUNTRY[lang] || "FRA";
  const autoCountry =
    prefCountry || detected || browserCountry || fallbackCountry;
  const country = override || autoCountry;

  return {
    country,
    autoCountry,
    isOverride: Boolean(override && override !== autoCountry),
    setCountry: setBroadcastCountryOverride,
    resetCountry: clearBroadcastCountryOverride,
  };
}
