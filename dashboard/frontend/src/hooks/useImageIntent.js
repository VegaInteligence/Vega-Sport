"use client";
import { useCallback, useEffect, useState } from "react";

// Shared pooled IntersectionObservers keyed by rootMargin to avoid creating
// one observer per <Media> instance (50-200+ observers per page -> 1).
const observerPool = new Map();
const callbackMap = new WeakMap();

function getSharedObserver(rootMargin) {
  let observer = observerPool.get(rootMargin);
  if (!observer) {
    observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const cb = callbackMap.get(entry.target);
          if (cb) {
            callbackMap.delete(entry.target);
            observer.unobserve(entry.target);
            cb();
          }
        }
      },
      { rootMargin, scrollMargin: "0px 480px" },
    );
    observerPool.set(rootMargin, observer);
  }
  return observer;
}

/** Prepare images one viewport ahead without starting optional data reads. */
export default function useImageIntent(key, enabled = true, margin) {
  const [node, setNode] = useState(null);
  const [seen, setSeen] = useState(null);
  const ref = useCallback((element) => setNode(element), []);
  useEffect(() => {
    if (!enabled || !node || seen === key) return;
    if (typeof IntersectionObserver === "undefined") {
      setSeen(key);
      return;
    }
    const observer = getSharedObserver(margin ?? `${Math.max(400, Math.round((window.innerHeight || 800) / 100) * 100)}px 0px`);
    const onVisible = () => setSeen(key);
    callbackMap.set(node, onVisible);
    observer.observe(node);
    return () => {
      if (callbackMap.get(node) === onVisible) callbackMap.delete(node);
      observer.unobserve(node);
    };
  }, [node, key, enabled, seen, margin]);
  return [ref, enabled && seen === key];
}
