"use client";
import { useLayoutEffect } from "react";
import { notifyDetailsListeners, seedDetails } from "../i18n/details-registry.js";

/** Synchronously seeds a non-FR SSR detail dictionary on detail routes without bloating RootLayout HTML. */
export default function DetailsSeed({ lang, details, children }) {
  if (lang && details) seedDetails(lang, details, { silent: true });
  useLayoutEffect(() => {
    if (lang && details) {
      seedDetails(lang, details, { silent: true });
      notifyDetailsListeners();
    }
  }, [lang, details]);
  return children;
}
