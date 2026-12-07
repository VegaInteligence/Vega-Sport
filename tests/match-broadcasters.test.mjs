import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import {
  auditBroadcastRights,
  BROADCAST_COUNTRIES,
  broadcastCountryFlag,
  broadcastTerritory,
  isBroadcastEligibleMatch,
  listCompetitionBroadcastCountries,
  normalizeBroadcastCountry,
  resolveCompetitionRightsKey,
  resolveMatchBroadcasters,
  RIGHTS_CYCLES,
  RIGHTS_REVIEWED_AT,
} from "../dashboard/frontend/src/services/broadcasters.js";
import {
  buildBroadcastAuditReport,
  detectReviewWindow,
} from "../dashboard/scripts/broadcast-rights-audit.mjs";
import { localizeCountry } from "../dashboard/frontend/src/i18n/countries.js";
import { SUPPORTED_LANGUAGES } from "../dashboard/frontend/src/i18n/config.js";
import { resolveI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal("next/dist/compiled/babel/plugin-transform-modules-commonjs");
const h = React.createElement;

test("country normalization handles ISO-2, ISO-3, Vega codes, and UK home nations", () => {
  assert.equal(normalizeBroadcastCountry("FR"), "FRA");
  assert.equal(normalizeBroadcastCountry("fr"), "FRA");
  assert.equal(normalizeBroadcastCountry("RU"), "RUS");
  assert.equal(normalizeBroadcastCountry("GB"), "GBR");
  assert.equal(normalizeBroadcastCountry("UK"), "GBR");
  assert.equal(normalizeBroadcastCountry("ENG"), "GBR");
  assert.equal(normalizeBroadcastCountry("SCO"), "GBR");
  assert.equal(normalizeBroadcastCountry("WAL"), "GBR");
  assert.equal(normalizeBroadcastCountry("DEU"), "GER");
  assert.equal(normalizeBroadcastCountry("NLD"), "NED");
  assert.equal(normalizeBroadcastCountry("CHE"), "SUI");
  assert.equal(normalizeBroadcastCountry("none"), null);
  assert.equal(normalizeBroadcastCountry("XX"), null);
  assert.equal(normalizeBroadcastCountry(""), null);
  assert.equal(broadcastTerritory("KSA"), "MENA");
  assert.equal(broadcastTerritory("MAR"), "MENA");
  assert.equal(broadcastCountryFlag("GBR"), "gb");
  assert.equal(broadcastCountryFlag("FRA"), "fr");
  assert.equal(broadcastCountryFlag("RUS"), "ru");
});

test("every broadcast market has a flag and localized display name in all 8 languages", () => {
  for (const code of BROADCAST_COUNTRIES) {
    assert.ok(broadcastCountryFlag(code), `Missing flag for ${code}`);
    for (const lang of SUPPORTED_LANGUAGES) {
      const label = localizeCountry(code, lang);
      assert.ok(label && label !== code, `Unlocalized country ${code} in ${lang}`);
    }
  }
});

test("Ligue 1 and Champions League resolve accurately in France and Russia", () => {
  const psgToulouse = {
    id: "m_l1_001",
    leagueId: "l_3FJFUl",
    league: "Ligue 1",
    status: "scheduled",
    timeUtc: "2026-12-13T19:45:00Z",
    home: { id: "t_psg", name: "Paris Saint-Germain" },
    away: { id: "t_tfc", name: "Toulouse" },
  };
  const frL1 = resolveMatchBroadcasters(psgToulouse, "FR");
  assert.equal(frL1.country, "FRA");
  assert.deepEqual(
    frL1.channels.map((c) => c.name),
    ["Ligue 1+", "DAZN"],
  );
  assert.equal(frL1.channels[1].noteKey, "partnerDistributor");

  const ruL1 = resolveMatchBroadcasters(psgToulouse, "RU");
  assert.equal(ruL1.country, "RUS");
  assert.deepEqual(
    ruL1.channels.map((c) => c.name),
    ["Okko"],
  );
  assert.equal(ruL1.precision, "exclusive");

  const uclMatch = {
    id: "m_ucl_001",
    leagueId: "l_0bfbkO",
    league: "Champions League",
    status: "in_play",
    timeUtc: "2026-12-09T20:00:00Z", // Wednesday
    home: { id: "t_psg", name: "Paris Saint-Germain" },
    away: { id: "t_rma", name: "Real Madrid" },
  };
  const frUcl = resolveMatchBroadcasters(uclMatch, "FRA");
  assert.deepEqual(
    frUcl.channels.map((c) => c.name),
    ["Canal+"],
  );
  assert.equal(frUcl.precision, "exclusive");

  const frUclFinal = resolveMatchBroadcasters(
    { ...uclMatch, roundName: "Final" },
    "FRA",
  );
  assert.deepEqual(
    frUclFinal.channels.map((c) => c.name),
    ["Canal+", "M6"],
  );
  assert.equal(frUclFinal.channels[1].noteKey, "finalFreeToAir");

  const ruUcl = resolveMatchBroadcasters(uclMatch, "RUS");
  assert.deepEqual(
    ruUcl.channels.map((c) => c.name),
    ["Okko"],
  );
  assert.equal(ruUcl.precision, "exclusive");
});

test("deterministic kickoff-slot, club-home, date, and global rules work as expected", () => {
  // Bundesliga 2025-2029 cycle in Germany: Sat 15:30 Berlin = Sky single + DAZN Konferenz, Sun = DAZN, Fri = Sky
  const buliSat1530 = {
    leagueId: "l_1Isor4",
    timeUtc: "2026-12-12T14:30:00Z", // 15:30 CET
  };
  const gerSat = resolveMatchBroadcasters(buliSat1530, "DE");
  assert.equal(gerSat.precision, "slot");
  assert.deepEqual(
    gerSat.channels.map((c) => [c.name, c.noteKey]),
    [
      ["Sky Sport", "singleMatch"],
      ["DAZN", "konferenz"],
    ],
  );
  const gerSun = resolveMatchBroadcasters(
    { leagueId: "l_1Isor4", timeUtc: "2026-12-13T16:30:00Z" },
    "GER",
  );
  assert.equal(gerSun.precision, "slot");
  assert.deepEqual(
    gerSun.channels.map((c) => c.name),
    ["DAZN"],
  );
  const gerFri = resolveMatchBroadcasters(
    { leagueId: "l_1Isor4", timeUtc: "2026-12-11T19:30:00Z" },
    "GER",
  );
  assert.equal(gerFri.precision, "slot");
  assert.deepEqual(
    gerFri.channels.map((c) => c.name),
    ["Sky Sport"],
  );

  // Premier League UK Sat 12:30 -> TNT Sports, Sunday -> Sky Sports, Russia -> unavailable (with other countries)
  const eplSatEarly = resolveMatchBroadcasters(
    { leagueId: "l_4WFCIZ", timeUtc: "2026-12-12T12:30:00Z" },
    "GB",
  );
  assert.equal(eplSatEarly.country, "GBR");
  assert.equal(eplSatEarly.precision, "slot");
  assert.deepEqual(
    eplSatEarly.channels.map((c) => c.name),
    ["TNT Sports"],
  );

  const eplSun = resolveMatchBroadcasters(
    { leagueId: "l_4WFCIZ", timeUtc: "2026-12-13T16:30:00Z" },
    "SCO",
  );
  assert.equal(eplSun.country, "GBR");
  assert.deepEqual(
    eplSun.channels.map((c) => c.name),
    ["Sky Sports"],
  );

  const eplRu = resolveMatchBroadcasters({ leagueId: "l_4WFCIZ" }, "RUS");
  assert.equal(eplRu.country, "RUS");
  assert.deepEqual(eplRu.channels, []);
  assert.ok(eplRu.availableCountries.includes("FRA"));
  assert.ok(eplRu.availableCountries.includes("GBR"));

  // Champions League UK Tuesday vs Wednesday
  const uclTueUk = resolveMatchBroadcasters(
    { leagueId: "l_0bfbkO", timeUtc: "2026-12-08T20:00:00Z" },
    "GBR",
  );
  assert.deepEqual(
    uclTueUk.channels.map((c) => c.name),
    ["TNT Sports", "Prime Video"],
  );
  const uclWedUk = resolveMatchBroadcasters(
    { leagueId: "l_0bfbkO", timeUtc: "2026-12-09T20:00:00Z" },
    "GBR",
  );
  assert.deepEqual(
    uclWedUk.channels.map((c) => c.name),
    ["TNT Sports"],
  );

  // UEFA Europa League in France transitions from Canal+ (2026) to beIN Sports (Jan 2027)
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_38d9HA", date: "2026-12-10" }, "FRA").channels.map((c) => c.name),
    ["Canal+"],
  );
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_38d9HA", date: "2027-01-21" }, "FRA").channels.map((c) => c.name),
    ["beIN Sports"],
  );

  // Liga Portugal: Benfica home = BTV, other home = Sport TV
  assert.deepEqual(
    resolveMatchBroadcasters(
      { leagueId: "l_4QexZg", home: { name: "SL Benfica" }, away: { name: "FC Porto" } },
      "POR",
    ).channels.map((c) => c.name),
    ["BTV"],
  );
  assert.deepEqual(
    resolveMatchBroadcasters(
      { leagueId: "l_4QexZg", home: { name: "FC Porto" }, away: { name: "SL Benfica" } },
      "POR",
    ).channels.map((c) => c.name),
    ["Sport TV"],
  );

  // MLS global Apple TV fallback
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_0eg6C9" }, "FRA").channels.map((c) => c.name),
    ["Apple TV"],
  );
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_0eg6C9" }, "RUS").channels.map((c) => c.name),
    ["Apple TV"],
  );

  // MENA territory folding
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_0bfbkO" }, "MAR").channels.map((c) => c.name),
    ["beIN Sports"],
  );
  assert.deepEqual(
    resolveMatchBroadcasters({ leagueId: "l_0Lpz1f" }, "KSA").channels.map((c) => c.name),
    ["SSC / Shahid"],
  );
});

test("per-match overrides and name-based fallbacks take effect cleanly", () => {
  const customMatch = {
    leagueId: "l_3FJFUl",
    broadcasts: {
      FRA: [{ id: "canal_plus" }],
    },
  };
  const resolved = resolveMatchBroadcasters(customMatch, "FRA");
  assert.equal(resolved.precision, "match");
  assert.deepEqual(
    resolved.channels.map((c) => c.name),
    ["Canal+"],
  );

  assert.equal(
    resolveCompetitionRightsKey({ league: "Coupe de France", country: "FRA" }),
    "open-cup:france-cup",
  );
  assert.equal(
    resolveCompetitionRightsKey({ league: "Premier League", country: "RUS" }),
    "l_2Mh0jT",
  );
  assert.equal(
    resolveCompetitionRightsKey({ league: "Premier League", country: "ENG" }),
    "l_4WFCIZ",
  );
  assert.equal(resolveMatchBroadcasters({ leagueId: "l_unknown_999" }, "FRA"), null);
  assert.deepEqual(listCompetitionBroadcastCountries({ leagueId: "l_unknown_999" }), []);
});

test("isBroadcastEligibleMatch restricts display to upcoming and live matches only", () => {
  const scheduled = { id: "m_1", status: "scheduled" };
  const inPlay = { id: "m_2", status: "in_play" };
  const finished = { id: "m_3", status: "finished" };

  assert.equal(isBroadcastEligibleMatch(scheduled, { upcoming: true }), true);
  assert.equal(isBroadcastEligibleMatch(inPlay, { running: true }), true);
  assert.equal(isBroadcastEligibleMatch(inPlay, { inPlayNoCore: true }), true);
  assert.equal(isBroadcastEligibleMatch(finished, { isFinishedStatus: true }), false);
  assert.equal(isBroadcastEligibleMatch(scheduled, { upcoming: true, isFinishedStatus: true }), false);
  assert.equal(isBroadcastEligibleMatch(finished, {}), false);
  assert.equal(isBroadcastEligibleMatch(null, { upcoming: true }), false);
});

test("MatchBroadcastStrip and MatchBroadcastCard render cleanly in SSR for France, Russia, and unavailable markets", async () => {
  let mockCountry = "FRA";
  const filename = path.join(root, "dashboard/frontend/src/components/MatchBroadcast.jsx");
  const code = babel.transformSync(await fs.readFile(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;

  const stubs = {
    react: React,
    "react-dom": { createPortal: () => null },
    "./Icon.jsx": { __esModule: true, default: ({ name }) => h("i", { "data-icon": name }) },
    "./NationalFlag.jsx": { __esModule: true, default: ({ code }) => h("span", { "data-flag": code }) },
    "./UI.jsx": {
      Card: ({ title, action, children, ...rest }) =>
        h("section", { "data-card": title, ...rest }, action, children),
    },
    "../hooks/useBroadcastCountry.js": {
      __esModule: true,
      default: () => ({
        country: mockCountry,
        autoCountry: mockCountry,
        isOverride: false,
        setCountry: () => {},
        resetCountry: () => {},
      }),
    },
    "../i18n/countries.js": { localizeCountry },
    "../services/broadcasters.js": { broadcastCountryFlag, resolveMatchBroadcasters },
    "./MatchBroadcast.module.css": {
      __esModule: true,
      default: new Proxy({}, { get: (_t, prop) => String(prop) }),
    },
  };

  const mod = { exports: {} };
  vm.runInThisContext("(function(require,module,exports){" + code + "\n})", { filename })(
    (name) => {
      if (name in stubs) return stubs[name];
      const i18n = resolveI18nStub(name);
      if (i18n) return i18n;
      throw new Error("Unexpected import " + name);
    },
    mod,
    mod.exports,
  );
  const { MatchBroadcastStrip, MatchBroadcastCard } = mod.exports;

  // 1. Ligue 1 in France -> Ligue 1+ and DAZN
  mockCountry = "FRA";
  const l1Match = { id: "m_psg_tfc", leagueId: "l_3FJFUl", status: "scheduled" };
  const frStrip = renderToStaticMarkup(h(MatchBroadcastStrip, { match: l1Match }));
  assert.match(frStrip, /data-match-broadcast="strip"/);
  assert.match(frStrip, /data-country="FRA"/);
  assert.match(frStrip, /Ligue 1\+/);
  assert.match(frStrip, /DAZN/);

  const frCard = renderToStaticMarkup(h(MatchBroadcastCard, { match: l1Match }));
  assert.match(frCard, /data-match-broadcast="card"/);
  assert.match(frCard, /Diffusion TV/);
  assert.match(frCard, /Ligue 1\+/);
  assert.match(frCard, /DAZN/);

  // 2. Champions League in Russia -> Okko
  mockCountry = "RUS";
  const uclMatch = { id: "m_ucl", leagueId: "l_0bfbkO", status: "in_play" };
  const ruStrip = renderToStaticMarkup(h(MatchBroadcastStrip, { match: uclMatch }));
  assert.match(ruStrip, /data-country="RUS"/);
  assert.match(ruStrip, /Okko/);
  assert.doesNotMatch(ruStrip, /Canal\+/);

  // 3. Premier League in Russia -> graceful unavailable state + quick country switches
  const eplMatch = { id: "m_epl", leagueId: "l_4WFCIZ", status: "scheduled" };
  const ruEplCard = renderToStaticMarkup(h(MatchBroadcastCard, { match: eplMatch }));
  assert.match(ruEplCard, /Aucun diffuseur officiel/);
  assert.match(ruEplCard, /France/);
  assert.match(ruEplCard, /Royaume-Uni/);

  // 4. Unknown competition -> renders nothing
  assert.equal(renderToStaticMarkup(h(MatchBroadcastStrip, { match: { leagueId: "l_none" } })), "");
  assert.equal(renderToStaticMarkup(h(MatchBroadcastCard, { match: { leagueId: "l_none" } })), "");
});

test("MatchDetail, MatchPreview, and MatchLive compile cleanly with broadcaster integration", async () => {
  for (const rel of [
    "dashboard/frontend/src/components/MatchDetail.jsx",
    "dashboard/frontend/src/components/MatchPreview.jsx",
    "dashboard/frontend/src/components/MatchLive.jsx",
    "dashboard/frontend/src/components/MatchBroadcast.jsx",
  ]) {
    const src = await fs.readFile(path.join(root, rel), "utf8");
    const out = babel.transformSync(src, {
      filename: path.basename(rel),
      babelrc: false,
      configFile: false,
      presets: [[preset, { runtime: "automatic" }]],
    });
    assert.ok(out?.code?.length > 100, `Failed to compile ${rel}`);
  }
});

test("semi-annual broadcast rights audit flags upcoming expiries, staleness, and workflow schedules", async () => {
  assert.match(RIGHTS_REVIEWED_AT, /^\d{4}-\d{2}-\d{2}$/);
  assert.ok(RIGHTS_CYCLES.length >= 20);

  // Winter break run on Dec 26, 2026: flags Jan 2027 UEL/UECL France shift and June 2027 UEFA/Ligue 1 cycles
  const winter = buildBroadcastAuditReport({ date: "2026-12-26" });
  assert.equal(winter.windowKind, "winter");
  assert.match(winter.title, /Trêve hivernale \(Noël\) 2026/);
  assert.equal(winter.audit.expired.length, 0);
  assert.equal(winter.audit.stale, false);
  assert.ok(winter.audit.expiringSoon.some((c) => c.validThrough === "2027-01-01"));
  assert.ok(winter.audit.expiringSoon.some((c) => c.competition === "Ligue 1" && c.country === "FRA"));
  assert.match(winter.body, /LFP 2027–2032/);

  // Pre-season run on Aug 1, 2027: > 180 days since Dec 7, 2026 -> stale=true and June 2027 contracts appear expired
  const preseason = buildBroadcastAuditReport({ date: "2027-08-01" });
  assert.equal(preseason.windowKind, "preseason");
  assert.match(preseason.title, /Reprise de saison 2027/);
  assert.equal(preseason.audit.stale, true);
  assert.ok(preseason.audit.expired.length > 0);
  assert.match(preseason.body, /Action immédiate — Droits expirés/);

  assert.equal(detectReviewWindow("2026-04-15"), "manual");
  const auditDirect = auditBroadcastRights("2026-12-26");
  assert.equal(auditDirect.stats.countriesCount, BROADCAST_COUNTRIES.length);

  // Verify GitHub Actions workflow has exact Dec 26 (09:00 CET = 08:00 UTC) and Aug 1 (09:00 CEST = 07:00 UTC) crons
  const wf = await fs.readFile(path.join(root, ".github/workflows/broadcast-rights-review.yml"), "utf8");
  assert.match(wf, /cron:\s*"0 8 26 12 \*"/);
  assert.match(wf, /cron:\s*"0 7 1 8 \*"/);
  assert.match(wf, /workflow_dispatch:/);
  assert.match(wf, /issues:\s*write/);
});
