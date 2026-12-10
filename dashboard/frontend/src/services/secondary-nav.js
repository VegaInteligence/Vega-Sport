/* Desktop secondary navbar scroll-takeover state machine.
 * Coordinates the primary .topbar with any page-level [data-secondary-nav] on screens >= 641 px:
 * - While scrolling down past the secondary nav's top slot, the primary header discreetly retracts
 *   and the secondary nav glides into its exact position (centered, 8 px from the top of the 56 px band).
 * - While scrolling back up (deliberate upward scroll or returning above the natural anchor),
 *   the primary header smoothly reappears and the secondary nav glides back beneath it (then returns
 *   seamlessly into document flow at the top of the page). */

export const SECONDARY_NAV_GAP = 8;
export const DIRECTION_THRESHOLD = 24;
export const REST_TOLERANCE = 1;

export function createSecondaryNavState() {
  return {
    active: false,
    stuck: false,
    takeover: false,
    lastScrollY: 0,
    lastNaturalTop: Infinity,
    accumulatedDelta: 0,
  };
}

export function stepSecondaryNavState(prev, input) {
  const {
    desktop,
    hasNav,
    scrollY,
    maxScroll = Infinity,
    naturalTop,
    headerHeight = 56,
    topbarBusy = false,
    gap = SECONDARY_NAV_GAP,
    directionThreshold = DIRECTION_THRESHOLD,
  } = input;

  const clampedMax = Number.isFinite(maxScroll)
    ? Math.max(0, maxScroll)
    : Infinity;
  const y = Math.min(
    Math.max(0, Number.isFinite(scrollY) ? scrollY : 0),
    clampedMax,
  );

  if (!desktop || !hasNav || !Number.isFinite(naturalTop)) {
    return {
      active: false,
      stuck: false,
      takeover: false,
      lastScrollY: y,
      lastNaturalTop: Infinity,
      accumulatedDelta: 0,
    };
  }

  const belowHeaderTop = headerHeight + gap;
  const takeoverTop = gap;
  const delta = prev.active ? y - prev.lastScrollY : 0;

  let accumulatedDelta = prev.active ? prev.accumulatedDelta : 0;
  if (delta !== 0) {
    if (
      (delta > 0 && accumulatedDelta < 0) ||
      (delta < 0 && accumulatedDelta > 0)
    ) {
      accumulatedDelta = delta;
    } else {
      accumulatedDelta += delta;
    }
  }

  let takeover = prev.active ? prev.takeover : false;
  const pastHandoff = naturalTop <= takeoverTop + REST_TOLERANCE;
  const wasAboveHandoff = prev.lastNaturalTop > takeoverTop + REST_TOLERANCE;

  if (topbarBusy || !pastHandoff) {
    takeover = false;
    if (topbarBusy) accumulatedDelta = 0;
  } else if (!takeover) {
    if (
      (prev.active && wasAboveHandoff && delta > 0) ||
      accumulatedDelta >= directionThreshold
    ) {
      takeover = true;
      accumulatedDelta = 0;
    }
  } else if (accumulatedDelta <= -directionThreshold) {
    takeover = false;
    accumulatedDelta = 0;
  }

  const stickyTop = takeover ? takeoverTop : belowHeaderTop;
  const stuck = naturalTop <= stickyTop + REST_TOLERANCE;

  return {
    active: true,
    stuck,
    takeover,
    lastScrollY: y,
    lastNaturalTop: naturalTop,
    accumulatedDelta,
  };
}
