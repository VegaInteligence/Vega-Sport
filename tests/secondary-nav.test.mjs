import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import {
  DIRECTION_THRESHOLD,
  SECONDARY_NAV_GAP,
  createSecondaryNavState,
  stepSecondaryNavState,
} from "../dashboard/frontend/src/services/secondary-nav.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const readSrc = (rel) => fs.readFile(path.join(root, "dashboard/frontend/src", rel), "utf8");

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

test("secondary-nav: wired across SiteHeader and every page-level secondary navbar", async () => {
  const headerSrc = await readSrc("components/SiteHeader.jsx");
  assert.match(headerSrc, /useSecondaryNavTakeover\(/);

  const checks = [
    ["components/MatchDetail.jsx", /className="match-view-tabs"[\s\S]*?data-secondary-nav=""/],
    ["components/ResearchUI.jsx", /data-secondary-nav=\{secondaryNav \? "" : undefined\}/],
    ["components/ClubScoutProfile.jsx", /<ResearchTabs[\s\S]*?secondaryNav/],
    ["components/NationPages.jsx", /<ResearchTabs[\s\S]*?secondaryNav/],
    ["components/NationPages.jsx", /className="power-tabs"[\s\S]*?data-secondary-nav=/],
    ["components/PlayerSeasonProfile.jsx", /<ResearchTabs[\s\S]*?secondaryNav/],
    ["components/PlayerWorkspace.jsx", /className="players-tabs-row" data-secondary-nav="row"/],
    ["components/EditionHeader.jsx", /className="edition-tools" data-secondary-nav="wrap"/],
    ["components/AccountLetter.jsx", /className="account-tabs-wrap" data-secondary-nav="wrap"/],
    ["views/PowerRankingPage.jsx", /className="power-tabs" data-secondary-nav="wrap"/],
    ["views/ClubsPage.jsx", /data-secondary-nav=\{sticky \? "" : undefined\}/],
    ["components/FantasyClubDashboard.jsx", /className="fc-tabs" data-secondary-nav=""/],
    ["views/MatchesPage.jsx", /className="matches-view-switch" data-secondary-nav=""/],
    ["views/ReportPage.jsx", /className="report-head" data-secondary-nav="row"/],
  ];
  for (const [file, pattern] of checks) {
    const src = await readSrc(file);
    assert.match(src, pattern, `${file} must wire data-secondary-nav`);
  }
});

test("secondary-nav: CSS centers every secondary navbar and hides topbar during desktop takeover", async () => {
  const navCss = await readSrc("navigation.css");
  assert.match(navCss, /html\[data-subnav-takeover="true"\]\s*\{[\s\S]*?--secondary-nav-top:\s*8px;/);
  assert.match(navCss, /html\[data-subnav-takeover="true"\] \.topbar\s*\{[\s\S]*?transform:\s*translateY\(-100%\);/);
  assert.match(navCss, /:root main\.workspace \[data-secondary-nav=""\]\s*\{[\s\S]*?margin-inline:\s*auto;/);

  const matchCss = await readSrc("match-analysis.css");
  assert.match(matchCss, /\.match-view-tabs\s*\{[\s\S]*?margin:\s*16px auto 20px;/);

  const playersCss = await readSrc("players-pills.css");
  assert.match(playersCss, /:root \.players-page \.player-main > \[role="tablist"\]\s*\{[\s\S]*?margin:\s*0 auto 16px;/);
  assert.match(playersCss, /:root \.players-page \.players-tabs-row\s*\{[\s\S]*?grid-template-columns:\s*minmax\(0, 1fr\) auto minmax\(0, 1fr\);/);

  const compCss = await readSrc("competitions-pills.css");
  assert.match(compCss, /:root \.competitions-page \.edition-head--page\s*\{\s*display:\s*contents;/);
  assert.match(compCss, /:root \.competitions-page \.edition-head--page \.edition-tools\s*\{[\s\S]*?margin:\s*0 auto 18px;/);

  const analysisCss = await readSrc("analysis.css");
  assert.match(analysisCss, /\.matches-view-switch\s*\{[\s\S]*?margin:\s*0 auto 16px;/);
});
