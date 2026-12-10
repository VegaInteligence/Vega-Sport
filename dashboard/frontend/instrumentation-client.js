// Explicit ?acceptance=1 only. Dynamically loaded so normal visitors never parse or bundle diagnostics.
try {
  if (
    typeof window !== "undefined" &&
    new URLSearchParams(window.location.search).get("acceptance") === "1"
  ) {
    void import("./src/services/navigation-acceptance.js")
      .then(({ startNavigationAcceptance }) => startNavigationAcceptance())
      .catch(() => {});
  }
} catch {
  // Optional diagnostics must never prevent hydration or navigation.
}
