"use client";
// Restores data-theme, link#vega-icon and meta#vega-theme-color when React re-creates the whole
// document (hydration bailout or Next CSR error recovery: #113). No-op on normal hydration.
import { useEffect, useLayoutEffect } from "react";
import { restoreTheme } from "../services/local-preferences.js";

const useIsoLayoutEffect = typeof window !== "undefined" ? useLayoutEffect : useEffect;

export default function ThemeRecovery() {
  useIsoLayoutEffect(() => {
    restoreTheme();
  }, []);
  return null;
}
