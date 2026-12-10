"use client";
// Zero-dependency native Core Web Vitals reporter (OPT-5F).
// Samples 10% of sessions, observes LCP, CLS, INP, FCP, and TTFB via PerformanceObserver,
// and flushes one compact same-origin beacon to /api/vitals on page hide (skipped in ?acceptance=1).
import { useEffect } from "react";

export const VITALS_SAMPLE_RATE = 0.1;

export default function WebVitalsReporter() {
  useEffect(() => {
    if (
      typeof window === "undefined" ||
      typeof PerformanceObserver !== "function" ||
      typeof navigator === "undefined" ||
      typeof navigator.sendBeacon !== "function"
    ) {
      return undefined;
    }
    if (new URLSearchParams(window.location.search).get("acceptance") === "1") {
      return undefined;
    }
    if (Math.random() >= VITALS_SAMPLE_RATE) {
      return undefined;
    }

    const initialPath = window.location.pathname || "/";
    const metrics = {};
    const observers = [];
    let clsValue = 0;
    let maxInp = 0;
    let flushed = false;

    try {
      const nav = performance.getEntriesByType?.("navigation")?.[0];
      if (nav && Number.isFinite(nav.responseStart) && nav.responseStart >= 0) {
        metrics.TTFB = Math.round(nav.responseStart);
      }
    } catch {}

    const observe = (type, onEntries, extra = {}) => {
      try {
        const obs = new PerformanceObserver((list) => onEntries(list.getEntries()));
        obs.observe({ type, buffered: true, ...extra });
        observers.push(obs);
      } catch {}
    };

    observe("largest-contentful-paint", (entries) => {
      const last = entries.at(-1);
      if (last && Number.isFinite(last.startTime)) metrics.LCP = Math.round(last.startTime);
    });
    observe("paint", (entries) => {
      for (const entry of entries) {
        if (entry.name === "first-contentful-paint" && Number.isFinite(entry.startTime)) {
          metrics.FCP = Math.round(entry.startTime);
        }
      }
    });
    observe("layout-shift", (entries) => {
      for (const entry of entries) {
        if (!entry.hadRecentInput && Number.isFinite(entry.value)) clsValue += entry.value;
      }
      metrics.CLS = Math.round(clsValue * 1000) / 1000;
    });
    observe(
      "event",
      (entries) => {
        for (const entry of entries) {
          if (entry.interactionId && Number.isFinite(entry.duration) && entry.duration > maxInp) {
            maxInp = entry.duration;
            metrics.INP = Math.round(maxInp);
          }
        }
      },
      { durationThreshold: 40 },
    );

    const flush = () => {
      if (flushed || !Object.keys(metrics).length) return;
      flushed = true;
      try {
        const payload = JSON.stringify({ path: initialPath, metrics });
        navigator.sendBeacon("/api/vitals", new Blob([payload], { type: "application/json" }));
      } catch {}
    };

    const onVisibility = () => {
      if (document.visibilityState === "hidden") flush();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", flush);

    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", flush);
      for (const obs of observers) {
        try {
          obs.disconnect();
        } catch {}
      }
    };
  }, []);

  return null;
}
