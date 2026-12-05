/**
 * Preload heavy match detail & preview JS chunks on pointer/focus intent (GH #394 SP-5)
 * so clicking a match renders immediately without waiting on dynamic import waterfalls.
 */
let started = false;

export function preloadMatchDetail() {
  if (started || typeof window === "undefined") return;
  started = true;
  void import("../components/MatchDetail.jsx").catch(() => {
    started = false;
  });
  void import("../components/MatchPreview.jsx").catch(() => {});
}
