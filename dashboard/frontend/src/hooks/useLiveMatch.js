"use client";
import { useEffect, useRef, useState } from "react";
import {
  applyLive,
  forgetLiveConfig,
  liveConfigured,
  loadLiveConfig,
  missing,
  newer,
  peekLiveConfig,
  peekLiveMatch,
  peekLiveScore,
  readLive,
  readLiveScores,
  rememberLiveMatch,
  subscribeLive,
} from "../services/live-client.js";

// The full state is read again every 30 s: a missed broadcast never lasts.
const REFRESH_MS = 30_000;
// After a gap or 503, the full read is retried with bounded attempts (CloudFront 2 s).
const RETRY_MS = 2_000,
  RETRIES = 3,
  MAX_PENDING = 100,
  PROBE_CAP_MS = 1_800;

const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
const isTerminalSettled = (doc, scoreOnly = false) => {
  if (!doc) return false;
  const f = doc.families;
  if (doc.status === "abandoned") return f?.score === "core";
  if (doc.status !== "finished") return false;
  if (scoreOnly) return f?.score === "core";
  return f?.score === "core" && f?.events === "core" && f?.stats === "core";
};

/** Live state plus initial-probe status `{ data, settling }` (GH #399, LP-09).
 * Synchronously seeds from the warm in-memory live cache when navigating from Home/Calendar,
 * eliminating the pre-match flash and wasted preview requests. */
export function useLiveMatchState(id, enabled, { scoreOnly = false } = {}) {
  const wanted = Boolean(enabled && id);
  const onlyScore = Boolean(scoreOnly);
  const readSeed = (matchId, cfg) => {
    if (!wanted || !liveConfigured(cfg)) return null;
    const opts = { origin: cfg.origin };
    return onlyScore
      ? (typeof peekLiveScore === "function" ? peekLiveScore(matchId, opts) : null)
      : (typeof peekLiveMatch === "function" ? peekLiveMatch(matchId, opts) : null);
  };
  const [config, setConfig] = useState(() => (wanted && typeof peekLiveConfig === "function" ? peekLiveConfig() : null));
  const [state, setState] = useState(() => readSeed(id, wanted && typeof peekLiveConfig === "function" ? peekLiveConfig() : null));
  // Deterministic across SSR & cold hydration (no window check): both initialize settling=true when wanted
  // and unseeded, avoiding SSR/client hydration mismatch; capped by PROBE_CAP_MS in effect below.
  const [settling, setSettling] = useState(() => Boolean(wanted && !readSeed(id, wanted && typeof peekLiveConfig === "function" ? peekLiveConfig() : null)));
  useEffect(() => {
    if (!wanted || !settling) return undefined;
    const cap = setTimeout(() => setSettling(false), PROBE_CAP_MS);
    return () => clearTimeout(cap);
  }, [wanted, settling, id]);
  const current = useRef(state);
  const refreshConfigRef = useRef(null);
  const refusedConfigRef = useRef(null);
  const settled = Boolean(state && state.match === id && !state._scoreOnlySeed && isTerminalSettled(state, onlyScore));
  useEffect(() => {
    if (!wanted) {
      setSettling(false);
      refreshConfigRef.current = null;
      refusedConfigRef.current = null;
      return undefined;
    }
    if (settled) {
      setSettling(false);
      refreshConfigRef.current = null;
      refusedConfigRef.current = null;
      return undefined;
    }
    let live = true,
      checkSeq = 0;
    const check = () => {
      const seq = ++checkSeq;
      if (refusedConfigRef.current) forgetLiveConfig(refusedConfigRef.current);
      return loadLiveConfig().then((settings) => {
        if (!live || seq !== checkSeq) return settings;
        const sig = settings ? JSON.stringify(settings) : null;
        if (refusedConfigRef.current && (!liveConfigured(settings) || JSON.stringify(refusedConfigRef.current) !== sig)) {
          refusedConfigRef.current = null;
        }
        setConfig((old) => (JSON.stringify(old) === sig ? old : settings));
        if (!liveConfigured(settings)) setSettling(false);
        return settings;
      });
    };
    refreshConfigRef.current = check;
    check();
    const timer = setInterval(check, REFRESH_MS);
    return () => {
      live = false;
      refreshConfigRef.current = null;
      refusedConfigRef.current = null;
      clearInterval(timer);
    };
  }, [wanted, settled]);
  const active = wanted && liveConfigured(config);
  useEffect(() => {
    if (!active) {
      current.current = null;
      setState(null);
      return undefined;
    }
    if (current.current?.match !== id) {
      const warm = readSeed(id, config);
      current.current = warm;
      setState(warm);
      setSettling(!warm);
    }
    let live = true,
      timer = null,
      retry = null,
      retryKind = null,
      activeRun = 0,
      loadSeq = 0,
      inFlightCount = 0,
      wantedRev = 0,
      runController = null,
      unsubscribe = () => {};
    const pending = new Map();
    const bufferMessage = (message) => {
      if (typeof message?.revision !== "number") return;
      pending.set(message.revision, message);
      if (pending.size > MAX_PENDING) {
        const oldest = Math.min(...pending.keys());
        pending.delete(oldest);
      }
    };
    const replayPending = (base) => {
      if (!base || pending.size === 0) return { state: base, gapRev: 0 };
      let next = base;
      let gapRev = 0;
      const ordered = [...pending.values()].sort((a, b) => (a.revision ?? 0) - (b.revision ?? 0));
      for (const msg of ordered) {
        const rev = msg.revision ?? 0;
        if (rev <= (next.revision ?? 0)) {
          pending.delete(rev);
        } else if (missing(next, msg)) {
          gapRev = Math.max(gapRev, rev);
        } else {
          next = applyLive(next, msg);
          pending.delete(rev);
        }
      }
      return { state: next, gapRev };
    };
    const clearRetry = () => {
      if (retry != null) {
        clearTimeout(retry);
        retry = null;
      }
      retryKind = null;
    };
    const scheduleRetry = (delay, kind, fn) => {
      clearRetry();
      retryKind = kind;
      retry = setTimeout(() => {
        retry = null;
        retryKind = null;
        fn();
      }, delay);
    };
    let handoffScoreRev = 0;
    let handoffFallback = null;
    const isSettled = (doc) => Boolean(doc && !doc._scoreOnlySeed && isTerminalSettled(doc, onlyScore) && handoffScoreRev === 0);
    const set = (next) => {
      current.current = next;
      if (!onlyScore && next && !next._scoreOnlySeed && typeof rememberLiveMatch === "function") {
        rememberLiveMatch(next, { origin: config?.origin });
      }
      setState(next);
      setSettling(false);
      if (isSettled(next)) stop();
    };
    const load = (atLeast = 0, attempt = 1) => {
      clearRetry();
      const run = activeRun;
      const seq = ++loadSeq;
      wantedRev = Math.max(wantedRev, atLeast);
      const target = wantedRev;
      const signal = runController?.signal;
      inFlightCount += 1;
      const fetchDoc = async () => {
        if (onlyScore && typeof readLiveScores === "function") {
          const batch = await readLiveScores({ config, signal, force: atLeast > 0 });
          if (batch !== null) return batch.matches?.[id] ?? null;
        }
        return readLive(id, { config, signal });
      };
      return fetchDoc()
        .then((body) => {
          if (run === activeRun) inFlightCount = Math.max(0, inFlightCount - 1);
          if (!live || run !== activeRun) return;
          setSettling(false);
          if (body === null && seq !== loadSeq) return;
          if (handoffScoreRev > 0 && body && (body.revision ?? 0) >= handoffScoreRev) {
            handoffScoreRev = 0;
            handoffFallback = null;
          }
          const genAdvanced = Boolean(
            Number.isFinite(body?.generation) &&
              Number.isFinite(current.current?.generation) &&
              body.generation > current.current.generation,
          );
          if (genAdvanced) {
            pending.clear();
            wantedRev = 0;
          }
          let next = newer(current.current, body) ? body : current.current;
          const replayed = replayPending(next);
          next = replayed.state;
          const gapRev = replayed.gapRev;
          if (gapRev > 0) wantedRev = Math.max(wantedRev, gapRev);
          if (next !== current.current) set(next);
          if (!live || run !== activeRun || seq !== loadSeq || isSettled(next)) return;
          const rev = next?.revision ?? 0;
          const needed = Math.max(genAdvanced ? 0 : target, wantedRev, handoffScoreRev);
          if (target === 0 && gapRev > rev) {
            load(needed, 1);
            return;
          }
          if (!next && pending.size > 0) {
            if (attempt < RETRIES) {
              const maxPending = Math.max(...pending.keys());
              scheduleRetry(RETRY_MS, "gap", () => load(Math.max(needed, maxPending), attempt + 1));
            } else wantedRev = 0;
            return;
          }
          const stillSeed = Boolean(next?._scoreOnlySeed && !onlyScore);
          if (next && !stillSeed && rev >= needed && handoffScoreRev === 0) {
            wantedRev = 0;
            return;
          }
          if (next && (stillSeed || rev < needed || handoffScoreRev > 0)) {
            if (attempt < RETRIES) {
              const delay = handoffScoreRev > 0 ? Math.max(RETRY_MS, 2_500) : RETRY_MS;
              scheduleRetry(delay, "gap", () => load(needed, attempt + 1));
            } else {
              wantedRev = 0;
              const fb = handoffFallback;
              handoffScoreRev = 0;
              handoffFallback = null;
              if (fb && newer(current.current, fb)) set(fb);
            }
          }
        })
        .catch((err) => {
          if (run === activeRun) inFlightCount = Math.max(0, inFlightCount - 1);
          if (!live || run !== activeRun || seq !== loadSeq) return;
          setSettling(false);
          if (err?.status === 503 && attempt < RETRIES) {
            scheduleRetry(err.retryAfterMs ?? RETRY_MS, "503", () => load(Math.max(target, wantedRev), attempt + 1));
          } else if (handoffScoreRev > 0 && attempt < RETRIES) {
            scheduleRetry(Math.max(RETRY_MS, 2_500), "gap", () => load(Math.max(target, handoffScoreRev), attempt + 1));
          } else {
            wantedRev = 0;
            const fb = handoffFallback;
            handoffScoreRev = 0;
            handoffFallback = null;
            if (fb && newer(current.current, fb)) set(fb);
          }
        });
    };
    const onMessage = (message) => {
      if (!live || !message || message.match !== id || isSettled(current.current)) return;
      if (current.current === null) {
        bufferMessage(message);
        if (typeof message.revision === "number") {
          wantedRev = Math.max(wantedRev, message.revision);
          if (inFlightCount === 0 && retry === null) load(message.revision, 1);
        }
        return;
      }
      if (missing(current.current, message)) {
        bufferMessage(message);
        wantedRev = Math.max(wantedRev, message.revision ?? 0);
        if (retryKind === "503" || retry !== null || inFlightCount > 0) return;
        load(wantedRev, 1);
        return;
      }
      let next = applyLive(current.current, message);
      if (next !== current.current) {
        const replayed = replayPending(next);
        next = replayed.state;
        // R2-P1-2 / PR#392 P2: when score hands over from live -> core via a families-only WS frame,
        // refresh the authoritative core score from HTTP (retrying past CloudFront's 2 s cache if needed)
        // before settling BOTH scoreOnly cards (via /live/scores) and full-detail MatchDetail subscribers!
        if (
          next.status === "finished" &&
          current.current?.families?.score !== "core" &&
          (!onlyScore || typeof readLiveScores === "function") &&
          Array.isArray(message.families) &&
          message.families.includes("score") &&
          !message.state
        ) {
          handoffScoreRev = Math.max(handoffScoreRev, message.revision ?? 0);
          handoffFallback = next;
          load(handoffScoreRev, 1);
          return;
        }
        set(next);
        if (!live || isSettled(next)) return;
        if (replayed.gapRev > (next.revision ?? 0)) {
          wantedRev = Math.max(wantedRev, replayed.gapRev);
          if (retryKind !== "503" && retry === null && inFlightCount === 0) load(wantedRev, 1);
        }
      }
    };
    const onRefused = () => {
      if (!live) return;
      refusedConfigRef.current = config;
      const refresh = refreshConfigRef.current;
      if (refresh) refresh();
      else forgetLiveConfig(config);
    };
    const start = () => {
      if (timer || isSettled(current.current)) return;
      activeRun += 1;
      loadSeq = 0;
      inFlightCount = 0;
      wantedRev = 0;
      runController = new AbortController();
      load(current.current?._scoreOnlySeed ? (current.current.revision ?? 0) : 0, 1);
      timer = setInterval(() => load(), REFRESH_MS);
      unsubscribe = subscribeLive(id, onMessage, {
        config,
        onRefused,
        onReconnect: () => load(),
      });
    };
    const stop = () => {
      activeRun += 1;
      inFlightCount = 0;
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
  }, [id, active, config, onlyScore]);
  const data = active && state?.match === id ? state : null;
  return { data, settling: Boolean(wanted && !data && settling) };
}

/** The live state of a match while `enabled` (services/live-client.js), else null. The live
 * settings (GET /live/config) are looked at every 30 s while the match is in its window:
 * read again after a failure, after 30 s of "live off", or immediately when AppSync
 * refuses the key; without live nothing more is asked. It only listens while the tab is on
 * screen (doc "Onglet visible uniquement"): a hidden tab unsubscribes, and coming back reads
 * the full state and subscribes again. */
export default function useLiveMatch(id, enabled, options = {}) {
  return useLiveMatchState(id, enabled, options).data;
}
