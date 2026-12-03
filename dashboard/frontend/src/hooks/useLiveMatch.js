"use client";
import { useEffect, useRef, useState } from "react";
import { applyLive, forgetLiveConfig, liveConfigured, loadLiveConfig, missing, newer, readLive, subscribeLive } from "../services/live-client.js";

// The full state is read again every 30 s: a missed broadcast never lasts.
const REFRESH_MS = 30_000;
// After a gap or 503, the full read is retried with bounded attempts (CloudFront 2 s).
const RETRY_MS = 2_000,
  RETRIES = 3,
  MAX_PENDING = 100;

const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";

/** The live state of a match while `enabled` (services/live-client.js), else null. The live
 * settings (GET /live/config) are looked at every 30 s while the match is in its window:
 * read again after a failure, after five minutes of "live off", or immediately when AppSync
 * refuses the key; without live nothing more is asked. It only listens while the tab is on
 * screen (doc "Onglet visible uniquement"): a hidden tab unsubscribes, and coming back reads
 * the full state and subscribes again. */
export default function useLiveMatch(id, enabled) {
  const [state, setState] = useState(null);
  const [config, setConfig] = useState(null);
  const current = useRef(null);
  const refreshConfigRef = useRef(null);
  const wanted = Boolean(enabled && id);
  useEffect(() => {
    if (!wanted) {
      refreshConfigRef.current = null;
      return undefined;
    }
    let live = true;
    const check = () =>
      loadLiveConfig().then((settings) => {
        if (live) setConfig((old) => (JSON.stringify(old) === JSON.stringify(settings) ? old : settings));
        return settings;
      });
    refreshConfigRef.current = check;
    check();
    const timer = setInterval(check, REFRESH_MS);
    return () => {
      live = false;
      refreshConfigRef.current = null;
      clearInterval(timer);
    };
  }, [wanted]);
  const active = wanted && liveConfigured(config);
  useEffect(() => {
    current.current = null;
    if (!active) {
      setState(null);
      return undefined;
    }
    setState((old) => (old?.match === id ? old : null));
    let live = true,
      timer = null,
      retry = null,
      activeRun = 0,
      loadSeq = 0,
      wantedRev = 0,
      runController = null,
      unsubscribe = () => {};
    const pending = new Map();
    const clearRetry = () => {
      if (retry != null) {
        clearTimeout(retry);
        retry = null;
      }
    };
    const scheduleRetry = (delay, fn) => {
      clearRetry();
      retry = setTimeout(() => {
        retry = null;
        fn();
      }, delay);
    };
    const set = (next) => {
      current.current = next;
      setState(next);
    };
    const load = (atLeast = 0, attempt = 1) => {
      clearRetry();
      const run = activeRun;
      const seq = ++loadSeq;
      wantedRev = Math.max(wantedRev, atLeast);
      const target = wantedRev;
      const signal = runController?.signal;
      return readLive(id, { config, signal })
        .then((body) => {
          if (!live || run !== activeRun) return;
          let next = newer(current.current, body) ? body : current.current;
          let gapRev = 0;
          if (next && pending.size > 0) {
            const buffered = [...pending.values()].sort((a, b) => (a.revision ?? 0) - (b.revision ?? 0));
            pending.clear();
            for (const msg of buffered) {
              const rev = msg.revision ?? 0;
              if (rev <= (next.revision ?? 0)) continue;
              if (missing(next, msg)) gapRev = Math.max(gapRev, rev);
              else next = applyLive(next, msg);
            }
          }
          if (gapRev > 0) wantedRev = Math.max(wantedRev, gapRev);
          if (next !== current.current) set(next);
          if (seq !== loadSeq) return;
          const rev = next?.revision ?? 0;
          const needed = Math.max(target, wantedRev);
          if (gapRev > rev) {
            load(needed, 1);
            return;
          }
          if (!next && pending.size > 0) {
            if (attempt < RETRIES) {
              const maxPending = Math.max(...pending.keys());
              scheduleRetry(RETRY_MS, () => load(Math.max(needed, maxPending), attempt + 1));
            } else wantedRev = 0;
            return;
          }
          if (next && rev >= needed) {
            wantedRev = 0;
            return;
          }
          if (next && rev < needed) {
            if (attempt < RETRIES) scheduleRetry(RETRY_MS, () => load(needed, attempt + 1));
            else wantedRev = 0;
          }
        })
        .catch((err) => {
          if (!live || run !== activeRun || seq !== loadSeq) return;
          if (err?.status === 503 && attempt < RETRIES) {
            scheduleRetry(err.retryAfterMs ?? RETRY_MS, () => load(Math.max(target, wantedRev), attempt + 1));
          } else {
            wantedRev = 0;
          }
        });
    };
    const onMessage = (message) => {
      if (!live || !message || message.match !== id) return;
      if (current.current === null) {
        if (typeof message.revision === "number") {
          pending.set(message.revision, message);
          if (pending.size > MAX_PENDING) {
            const oldest = Math.min(...pending.keys());
            pending.delete(oldest);
          }
        }
        return;
      }
      if (missing(current.current, message)) load(message.revision);
      else {
        const next = applyLive(current.current, message);
        if (next !== current.current) set(next);
      }
    };
    const onRefused = () => {
      if (!live) return;
      forgetLiveConfig();
      const refresh = refreshConfigRef.current;
      if (!refresh) return;
      Promise.resolve(refresh()).then((settings) => {
        if (live && settings && JSON.stringify(settings) === JSON.stringify(config)) forgetLiveConfig();
      });
    };
    const start = () => {
      if (timer) return;
      activeRun += 1;
      loadSeq = 0;
      wantedRev = 0;
      runController = new AbortController();
      load(0, 1);
      timer = setInterval(() => load(), REFRESH_MS);
      unsubscribe = subscribeLive(id, onMessage, {
        config,
        onRefused,
        onReconnect: () => load(),
      });
    };
    const stop = () => {
      activeRun += 1;
      wantedRev = 0;
      if (runController) {
        runController.abort();
        runController = null;
      }
      clearInterval(timer);
      clearRetry();
      pending.clear();
      timer = null;
      unsubscribe();
      unsubscribe = () => {};
    };
    const onVisibility = () => (visible() ? start() : stop());
    if (visible()) start();
    if (typeof document !== "undefined") document.addEventListener("visibilitychange", onVisibility);
    return () => {
      live = false;
      stop();
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [id, active, config]);
  return state;
}
