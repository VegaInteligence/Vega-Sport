"use client";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  applyLive,
  forgetLiveConfig,
  liveConfigured,
  loadLiveConfig,
  missing,
  newer,
  peekLiveConfig,
  peekLiveScores,
  readLiveScores,
  subscribeLive,
} from "../services/live-client.js";

const REFRESH_MS = 30_000;
const MAX_WS_SUBS = 40;

const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";

/**
 * Shared batch live scores for scoreboard/list views (`/matchs`, `MatchNav`):
 * fetches GET /live/scores once every 30 s (NEVER calling GET /live/matches/{id}, so
 * scoreboard pages never falsely stamp detail viewer demand) and multiplexes WebSocket
 * score deltas for active IDs over the single shared AppSync connection.
 */
export default function useLiveScores(ids, enabled = true) {
  const key = useMemo(() => {
    const clean = [];
    const seen = new Set();
    for (const id of ids || []) {
      if (typeof id === "string" && id && !seen.has(id)) {
        seen.add(id);
        clean.push(id);
      }
    }
    clean.sort();
    return clean.join(",");
  }, [ids]);
  const idList = useMemo(() => (key ? key.split(",") : []), [key]);
  const wanted = Boolean(enabled && idList.length > 0);
  const initialConfig = wanted && typeof peekLiveConfig === "function" ? peekLiveConfig() : null;
  const initialScores =
    initialConfig && typeof peekLiveScores === "function" ? peekLiveScores(idList, { origin: initialConfig.origin }) : {};
  const [config, setConfig] = useState(initialConfig);
  const [scores, setScores] = useState(() => initialScores);
  const currentRef = useRef(initialScores);
  const refusedRef = useRef(null);
  const refreshConfigRef = useRef(null);

  useEffect(() => {
    if (!wanted) {
      refreshConfigRef.current = null;
      refusedRef.current = null;
      return undefined;
    }
    let alive = true;
    let seq = 0;
    const check = () => {
      const n = ++seq;
      if (refusedRef.current) forgetLiveConfig(refusedRef.current);
      return loadLiveConfig().then((settings) => {
        if (!alive || n !== seq) return settings;
        const sig = settings ? JSON.stringify(settings) : null;
        if (refusedRef.current && (!liveConfigured(settings) || JSON.stringify(refusedRef.current) !== sig)) {
          refusedRef.current = null;
        }
        setConfig((old) => (JSON.stringify(old) === sig ? old : settings));
        return settings;
      });
    };
    refreshConfigRef.current = check;
    check();
    const timer = setInterval(check, REFRESH_MS);
    return () => {
      alive = false;
      refreshConfigRef.current = null;
      refusedRef.current = null;
      clearInterval(timer);
    };
  }, [wanted]);

  const active = wanted && liveConfigured(config);

  useEffect(() => {
    if (!active) {
      if (Object.keys(currentRef.current).length) {
        currentRef.current = {};
        setScores({});
      }
      return undefined;
    }
    let alive = true;
    let timer = null;
    let handoffTimer = null;
    let handoffAttempts = 0;
    let controller = null;
    let unsubs = [];
    let loadSeq = 0;
    let scoresUnavailable = false;
    const watched = new Set(idList);
    const handoffTargets = new Map();

    // P2-1: prune entries for matches no longer in the watched set immediately.
    const pruned = {};
    let hadExtra = false;
    for (const [id, val] of Object.entries(currentRef.current)) {
      if (watched.has(id)) pruned[id] = val;
      else hadExtra = true;
    }
    if (hadExtra) {
      currentRef.current = pruned;
      setScores(pruned);
    }

    const sameEntry = (a, b) =>
      a === b ||
      (Boolean(a && b) &&
        a.revision === b.revision &&
        a.generation === b.generation &&
        a.status === b.status &&
        a.minute === b.minute &&
        a.updatedAt === b.updatedAt &&
        a.freshAt === b.freshAt &&
        a.score?.home === b.score?.home &&
        a.score?.away === b.score?.away &&
        a.reds?.home === b.reds?.home &&
        a.reds?.away === b.reds?.away);

    const mergeBatch = (batch) => {
      if (!alive || !batch?.matches) return;
      const prevMap = currentRef.current;
      const next = {};
      for (const id of idList) {
        const incoming = batch.matches[id] ?? null;
        const prev = prevMap[id] ?? null;
        if (!incoming) continue; // P2-1: remove matches no longer present in authoritative /live/scores batch
        // R2-P2-5: order reschedules within the same generation strictly by revision; only reset on higher generation!
        const generationReset = Boolean(
          prev && incoming.generation != null && prev.generation != null && incoming.generation > prev.generation,
        );
        const olderGeneration = Boolean(
          prev && incoming.generation != null && prev.generation != null && incoming.generation < prev.generation,
        );
        if (olderGeneration) {
          next[id] = prev;
        } else {
          next[id] = !prev || generationReset || newer(prev, incoming) ? incoming : prev;
        }
      }
      const prevKeys = Object.keys(prevMap);
      const nextKeys = Object.keys(next);
      const changed =
        prevKeys.length !== nextKeys.length || nextKeys.some((id) => !sameEntry(prevMap[id], next[id]));
      if (changed) {
        currentRef.current = next;
        setScores(next);
      }
      // R2-P1-2: retry past CloudFront's 2 s cache if a families-only score handoff revision has not surfaced yet.
      let needRetry = false;
      for (const [id, targetRev] of [...handoffTargets.entries()]) {
        const item = batch.matches[id];
        if (!item || (item.revision ?? 0) >= targetRev) {
          handoffTargets.delete(id);
        } else {
          needRetry = true;
        }
      }
      if (needRetry && handoffAttempts < 3 && handoffTimer === null) {
        handoffTimer = setTimeout(() => {
          handoffTimer = null;
          handoffAttempts += 1;
          if (alive && !scoresUnavailable) load(true);
        }, 2_500);
      }
    };

    const load = (force = false) => {
      const seq = ++loadSeq;
      const signal = controller?.signal;
      return readLiveScores({ config, signal, force })
        .then((batch) => {
          if (!alive || seq !== loadSeq) return;
          if (batch === null) {
            scoresUnavailable = true;
            return;
          }
          scoresUnavailable = false;
          mergeBatch(batch);
        })
        .catch(() => {});
    };

    const onRefused = () => {
      if (!alive) return;
      refusedRef.current = config;
      const refresh = refreshConfigRef.current;
      if (refresh) refresh();
      else forgetLiveConfig(config);
    };

    const onMessage = (message) => {
      if (!alive || !message || !watched.has(message.match)) return;
      const prev = currentRef.current[message.match];
      if (!prev) {
        if (!scoresUnavailable) load(true);
        return;
      }
      if (missing(prev, message)) {
        if (!scoresUnavailable) load(true);
        return;
      }
      const updated = applyLive(prev, message);
      if (updated !== prev) {
        const next = { ...currentRef.current, [message.match]: updated };
        currentRef.current = next;
        setScores(next);
      }
      // P1-2 / R2-P1-2: on families-only score handoff, force-refresh /live/scores (retrying past 2 s cache if needed).
      if (Array.isArray(message.families) && message.families.includes("score") && !message.state && !scoresUnavailable) {
        handoffTargets.set(message.match, Math.max(handoffTargets.get(message.match) || 0, message.revision ?? 0));
        handoffAttempts = 0;
        load(true);
      }
    };

    const start = () => {
      if (timer) return;
      controller = new AbortController();
      load(false);
      timer = setInterval(() => {
        scoresUnavailable = false;
        load(true);
      }, REFRESH_MS);
      const subIds = idList.slice(0, MAX_WS_SUBS);
      let reconnectPending = false;
      unsubs = subIds.map((id) =>
        subscribeLive(id, onMessage, {
          config,
          onRefused,
          onReconnect: () => {
            if (reconnectPending) return;
            reconnectPending = true;
            Promise.resolve().then(() => {
              reconnectPending = false;
              if (alive) load(true);
            });
          },
        }),
      );
    };

    const stop = () => {
      if (controller) {
        controller.abort();
        controller = null;
      }
      if (timer != null) {
        clearInterval(timer);
        timer = null;
      }
      if (handoffTimer != null) {
        clearTimeout(handoffTimer);
        handoffTimer = null;
      }
      handoffTargets.clear();
      for (const u of unsubs) u();
      unsubs = [];
    };

    const onVisibility = () => (visible() ? start() : stop());
    if (visible()) start();
    if (typeof document !== "undefined") document.addEventListener("visibilitychange", onVisibility);
    return () => {
      alive = false;
      stop();
      if (typeof document !== "undefined") document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [active, config, key, idList]);

  return active ? scores : {};
}
