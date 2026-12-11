import test from "node:test";
import assert from "node:assert/strict";
import {
  DIRECTION_THRESHOLD,
  SECONDARY_NAV_GAP,
  createSecondaryNavState,
  stepSecondaryNavState,
} from "../dashboard/frontend/src/services/secondary-nav.js";

function runSteps(anchorDocY, scrollSequence, overrides = {}) {
  let state = createSecondaryNavState();
  const history = [];
  for (const item of scrollSequence) {
    const step = typeof item === "number" ? { scrollY: item } : item;
    const scrollY = step.scrollY;
    state = stepSecondaryNavState(state, {
      desktop: true,
      hasNav: true,
      scrollY,
      maxScroll: 2000,
      naturalTop: anchorDocY - scrollY,
      headerHeight: 56,
      topbarBusy: false,
      ...overrides,
      ...step,
    });
    history.push(state);
  }
  return history;
}

test("secondary-nav: smooth scroll down sticks under topbar then triggers takeover at the 8 px slot", () => {
  const [atTop, approach, underHeader, beforeHandoff, handoff, deep] = runSteps(356, [
    0,
    200,
    292, // naturalTop = 64 -> stuck under 56 + 8
    340, // naturalTop = 16 -> still under topbar
    348, // naturalTop = 8  -> crosses handoff scrolling down -> takeover!
    600,
  ]);
  assert.deepEqual({ active: atTop.active, stuck: atTop.stuck, takeover: atTop.takeover }, { active: true, stuck: false, takeover: false });
  assert.deepEqual({ stuck: approach.stuck, takeover: approach.takeover }, { stuck: false, takeover: false });
  assert.deepEqual({ stuck: underHeader.stuck, takeover: underHeader.takeover }, { stuck: true, takeover: false });
  assert.deepEqual({ stuck: beforeHandoff.stuck, takeover: beforeHandoff.takeover }, { stuck: true, takeover: false });
  assert.deepEqual({ stuck: handoff.stuck, takeover: handoff.takeover }, { stuck: true, takeover: true });
  assert.deepEqual({ stuck: deep.stuck, takeover: deep.takeover }, { stuck: true, takeover: true });
});

test("secondary-nav: fast wheel flick down engages takeover immediately", () => {
  const [, jumped] = runSteps(320, [0, 520]);
  assert.equal(jumped.takeover, true);
  assert.equal(jumped.stuck, true);
});

test("secondary-nav: micro upward jitter does not flicker; deliberate scroll up reveals topbar", () => {
  const seq = runSteps(320, [
    0,
    500, // takeover true
    500 - (DIRECTION_THRESHOLD - 10), // tiny jitter up: stays in takeover
    500 - (DIRECTION_THRESHOLD + 4), // deliberate scroll up: topbar reappears
    500 - (DIRECTION_THRESHOLD + 4) + 10, // tiny down jitter: stays revealed
    500 - (DIRECTION_THRESHOLD + 4) + DIRECTION_THRESHOLD + 6, // deliberate scroll down: takeover again
  ]);
  assert.equal(seq[1].takeover, true);
  assert.equal(seq[2].takeover, true);
  assert.equal(seq[3].takeover, false);
  assert.equal(seq[3].stuck, true);
  assert.equal(seq[4].takeover, false);
  assert.equal(seq[5].takeover, true);
});

test("secondary-nav: slowly scrolling back above anchor always restores topbar and unsticks", () => {
  const seq = runSteps(320, [
    0,
    400, // takeover true (naturalTop = -80)
    315, // naturalTop = 5, delta = -85 -> releases takeover
    254, // naturalTop = 66 > 64 + 1 -> unsticks cleanly back into flow
    0,
  ]);
  assert.equal(seq[1].takeover, true);
  assert.equal(seq[2].takeover, false);
  assert.equal(seq[2].stuck, true);
  assert.equal(seq[3].stuck, false);
  assert.equal(seq[4].stuck, false);
  assert.equal(seq[4].takeover, false);

  // Even 1 px steps from naturalTop = 8 back to 10 (< DIRECTION_THRESHOLD) release takeover.
  let s = runSteps(320, [0, 312])[1]; // naturalTop = 8, takeover = true
  assert.equal(s.takeover, true);
  s = stepSecondaryNavState(s, {
    desktop: true,
    hasNav: true,
    scrollY: 310,
    maxScroll: 2000,
    naturalTop: 10, // > SECONDARY_NAV_GAP + 1
    headerHeight: 56,
  });
  assert.equal(s.takeover, false);
});

test("secondary-nav: topbar focus/search/menu lock prevents hiding and releases active takeover", () => {
  const seq = runSteps(320, [
    0,
    500,
    { scrollY: 500, topbarBusy: true },
    { scrollY: 620, topbarBusy: true },
    { scrollY: 660, topbarBusy: false },
  ]);
  assert.equal(seq[1].takeover, true);
  assert.equal(seq[2].takeover, false);
  assert.equal(seq[3].takeover, false);
  assert.equal(seq[4].takeover, true);
});

test("secondary-nav: bottom rubber-band overscroll never triggers false reveal", () => {
  const seq = runSteps(320, [
    { scrollY: 0, maxScroll: 1000 },
    { scrollY: 1000, maxScroll: 1000 },
    { scrollY: 1040, maxScroll: 1000 }, // overscroll past bottom
    { scrollY: 1000, maxScroll: 1000 }, // bounce back to bottom
  ]);
  assert.equal(seq[1].takeover, true);
  assert.equal(seq[2].takeover, true);
  assert.equal(seq[3].takeover, true);
});

test("secondary-nav: disables cleanly on phone viewports or pages without a secondary nav", () => {
  const seq = runSteps(320, [
    0,
    500,
    { scrollY: 500, desktop: false },
    { scrollY: 500, desktop: true, hasNav: false },
  ]);
  assert.equal(seq[1].takeover, true);
  assert.deepEqual({ active: seq[2].active, stuck: seq[2].stuck, takeover: seq[2].takeover }, { active: false, stuck: false, takeover: false });
  assert.deepEqual({ active: seq[3].active, stuck: seq[3].stuck, takeover: seq[3].takeover }, { active: false, stuck: false, takeover: false });
  assert.equal(SECONDARY_NAV_GAP, 8);
});
