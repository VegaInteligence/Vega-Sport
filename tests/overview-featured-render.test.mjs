import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import vm from "node:vm";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { defaultI18nStub } from "./support/render-component.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireLocal = createRequire(path.join(root, "dashboard/package.json"));
const React = requireLocal("react");
const { renderToStaticMarkup } = requireLocal("react-dom/server");
const babel = requireLocal("next/dist/compiled/babel/core");
const preset = requireLocal("next/dist/compiled/babel/preset-react");
const commonjs = requireLocal(
  "next/dist/compiled/babel/plugin-transform-modules-commonjs",
);
const h = React.createElement;
const src = (file) => import(path.join(root, "dashboard/frontend/src", file));

const PORTUGAL = "l_4QexZg",
  PREMIER = "l_4WFCIZ",
  UCL = "l_0bfbkO";
const match = (id, leagueId, date, home, away, hs, as) => ({
  id,
  leagueId,
  league: leagueId,
  date,
  timeUtc: date + "T19:00:00Z",
  status: "finished",
  home: { id: home.id, name: home.name, score: hs },
  away: { id: away.id, name: away.name, score: as },
});
const braga = match(
  "braga",
  PORTUGAL,
  "2026-11-01",
  { id: "braga", name: "Braga" },
  { id: "fama", name: "Famalicão" },
  3,
  0,
);
const arsenal = match(
  "arsenal-match",
  PREMIER,
  "2026-11-01",
  { id: "t_0BrMnM", name: "Liverpool" },
  { id: "t_1gkhxH", name: "Arsenal" },
  0,
  1,
);
const quarterLegs = Array.from({ length: 8 }, (_, i) => ({
  id: "q" + i,
  date: "2027-04-1" + (i % 2 ? 4 : 7),
  time_utc: "2027-04-14T19:00:00Z",
  status: "finished",
  league: { id: UCL },
  home_team: { id: "a" + i, name: "A" + i },
  away_team: { id: "b" + i, name: "B" + i },
  score_home: 1,
  score_away: 0,
}));

async function overview({
  context,
  params = "",
  rounds = {},
  ranking = null,
  now = "2026-11-01T21:00:00Z",
  summary,
  onRead = () => {},
  personal = null,
  lists = [],
}) {
  const stubs = {
    react: {
      ...React,
      useState: (initial) =>
        React.useState(
          typeof initial === "function" ? () => Date.parse(now) : initial,
        ),
    },
    "next/link": {
      __esModule: true,
      default: ({ href, children, ...props }) =>
        h("a", { href, ...props }, children),
    },
    "next/navigation": { useSearchParams: () => new URLSearchParams(params) },
    "../components/Layout.jsx": {
      __esModule: true,
      default: ({ children }) => h("main", null, children),
    },
    "../hooks/FootballContext.jsx": { useFootball: () => context },
    "../hooks/ResearchContext.jsx": {
      useResearch: () => ({ ready: true, data: { lists } }),
    },
    "../services/resource-bootstrap.js": { useResourceBootstrap: () => null },
    "../services/home-bootstrap-preferences.js": { mirrorHomeState: () => {} },
    "../components/HomeSkeleton.jsx": {
      __esModule: true,
      default: () => h("div", { "data-page-loading": "" }, "Chargement de la synthèse…"),
    },
    "../components/UI.jsx": {
      Empty: ({ children }) => h("div", { "data-empty": "" }, children),
      AsyncState: ({ resource, children, loading }) =>
        resource.loading
          ? loading
          : resource.error
            ? h("div", { role: "alert" }, resource.error)
            : children(resource.value),
    },
    "../hooks/useCompactRead.js": {
      __esModule: true,
      default: (kind, values, options = {}) => {
        // A disabled read (the favourites' read of a visitor without favourites) requests nothing.
        if (options.enabled !== false) onRead(kind, values);
        if (!summary)
          throw new Error("Legacy home must not request compact data");
        if (kind === "home-favourites") return options.enabled === false ? { loading: false } : personal;
        return summary;
      },
    },
    "../services/compact-reads.js": await src("services/compact-reads.js"),
    "../services/fixtures.js": await src("services/fixtures.js"),
    "../components/HomeSettings.jsx": {
      __esModule: true,
      default: () => null,
    },
    "../components/HomeMatchday.jsx": {
      HomeTicker: ({ results }) =>
        h("nav", { "data-ticker": results.map((m) => m.id).join(",") }),
      MatchOfTheWeek: ({ match }) =>
        h(
          "section",
          { "data-motw": match.id },
          match.home.name + " – " + match.away.name,
        ),
      NumberOfTheWeek: () => null,
    },
    "../components/HomePlayers.jsx": {
      AlsoShone: ({ performances }) => h("section", { "data-also": (performances || []).length }),
      YourPlayers: ({ players }) => h("section", { "data-yours": (players || []).map((p) => p.playerId).join(",") }),
      Finishing: () => null,
      PlayerOfTheWeek: ({ performance }) =>
        performance
          ? h("section", { "data-potw": performance.id }, performance.name)
          : null,
      SeasonScorers: () => null,
    },
    "../components/HomeSeason.jsx": {
      BallonDorRace: () => h("div", { "data-race": "" }),
      BallonDorTeaser: () => h("div", { "data-teaser": "" }),
      BestDefence: () => null,
      NextMatches: ({ highlights }) => h("section", { "data-next": highlights.map((m) => m.fixture.id).join(",") }),
      TitleRace: () => null,
      WinStreak: ({ next }) =>
        h("span", { "data-streak-next": next?.fixture?.id || "" }),
    },
    "../services/format.js": { number: String },
    "../services/resources.js": {
      json: async () => ({}),
      useResource: () => ({ loading: false, value: rounds }),
    },
    "../services/competition-identity.js": await src(
      "services/competition-identity.js",
    ),
    "../services/ballon-dor.js": { useBallonDorRanking: () => ranking },
    "../data-url.js": { dataUrl: (file) => "/data/" + file },
    "../services/home-insights.js": await src("services/home-insights.js"),
    "../services/home-upcoming.js": await src("services/home-upcoming.js"),
    "../services/home-country.js": await src("services/home-country.js"),
    "../i18n/I18nProvider.jsx": defaultI18nStub,
    "../components/PageFeedback.jsx": { __esModule: true, default: () => null },
    "../services/publication-change.js": { isExplicitPublication: () => false },
    "../services/visitor-country.js": {
      readCachedVisitorCountry: () => ({ country: null, fresh: false }),
      fetchVisitorCountry: async () => null,
      writeCachedVisitorCountry: () => {},
    },
    "../services/home-priority.js": await src("services/home-priority.js"),
    "../services/preference-effects.js": await src("services/preference-effects.js"),
    "../../../shared/competition-scope.js": await import(
      path.join(root, "dashboard/shared/competition-scope.js")
    ),
  };
  const filename = path.join(
    root,
    "dashboard/frontend/src/views/OverviewPage.jsx",
  );
  const compiled = babel.transformSync(await fs.readFile(filename, "utf8"), {
    presets: [[preset, { runtime: "classic" }]],
    plugins: [commonjs],
    babelrc: false,
    configFile: false,
    filename,
  }).code;
  const mod = { exports: {} };
  vm.runInThisContext(
    "(function(require,module,exports){" + compiled + "\n})",
    { filename },
  )(
    (name) => {
      if (name.endsWith(".css")) return {};
      if (!(name in stubs)) throw Error("Unexpected import " + name);
      return stubs[name];
    },
    mod,
    mod.exports,
  );
  return renderToStaticMarkup(h(mod.exports.default));
}

function context(overrides = {}) {
  return {
    filters: { league: "all", query: "" },
    preferences: { favoriteLeagueIds: [], onboardingComplete: false },
    focus: "all",
    matches: [braga, arsenal],
    rows: [],
    data: { fixtures: [], matches: [braga, arsenal], competitions: [] },
    competitions: [],
    catalog: [],
    allCompetitions: [],
    manifest: { defaultSeason: "2026/2027", seasons: [] },
    season: "2026/2027",
    href: (url, params = {}) => url + "?" + new URLSearchParams(params),
    setPlayer: () => {},
    ...overrides,
  };
}

test("the home features the big match of the week within the followed competitions", async () => {
  const rendered = await overview({ context: context() });
  assert.match(rendered, /data-motw="arsenal-match"/);
  assert.match(rendered, /Liverpool – Arsenal/);
  // The week in progress says its dates only (hugo, 27 Nov 2026: « enleve · résultats provisoires »).
  assert.match(rendered, /Semaine en cours/);
  assert.doesNotMatch(rendered, /provisoires/);
  assert.match(
    rendered,
    /data-ticker="(braga,arsenal-match|arsenal-match,braga)"/,
  );

  const portugal = await overview({
    context: context({
      preferences: { favoriteLeagueIds: [PORTUGAL], onboardingComplete: true },
    }),
  });
  assert.match(portugal, /data-motw="braga"/);
  assert.doesNotMatch(portugal, /Arsenal/);
});

test("the default home leaves out leagues outside the Top 7 Europe and the European cups", async () => {
  const swedish = match(
    "swede",
    "l_1XsMdH",
    "2026-11-01",
    { id: "x", name: "Mjällby" },
    { id: "y", name: "Kalmar" },
    2,
    0,
  );
  const rendered = await overview({
    context: context({ matches: [swedish, arsenal] }),
  });
  assert.doesNotMatch(rendered, /swede/);
  const everything = await overview({
    context: context({
      matches: [swedish, arsenal],
      preferences: { favoriteLeagueIds: [], onboardingComplete: true },
    }),
  });
  assert.match(everything, /swede/);
});

test("the Ballon d'Or race needs both the end of the quarter-finals and the STATARENA ranking", async () => {
  const ranking = [1, 2, 3].map((rank) => ({
    rank,
    name: "Joueur " + rank,
    team: "Club",
    score: 90 - rank,
  }));
  const rounds = Object.fromEntries(
    quarterLegs.map((f) => [f.id, { name: "1/4" }]),
  );
  const played = context({
    data: {
      fixtures: quarterLegs,
      matches: [braga, arsenal],
      competitions: [],
    },
  });

  const before = await overview({ context: context(), ranking });
  assert.match(before, /data-teaser/);
  assert.doesNotMatch(before, /data-race/);

  // The ranking is empty: the banner stays, no stand-in list replaces it.
  const empty = await overview({ context: played, rounds });
  assert.match(empty, /data-teaser/);
  assert.doesNotMatch(empty, /data-race/);

  const after = await overview({ context: played, rounds, ranking });
  assert.match(after, /data-race/);
  assert.doesNotMatch(after, /data-teaser/);

  const forced = await overview({
    context: context(),
    params: "ballondor=ouvert",
    ranking,
  });
  assert.match(forced, /data-race/);
});

test("a selection without finished matches shows an empty state", async () => {
  const rendered = await overview({ context: context({ matches: [] }) });
  assert.match(rendered, /data-empty/);
});

test("a new week keeps the latest played week until its first result", async () => {
  const monday = await overview({
    context: context(),
    now: "2026-11-02T12:00:00Z",
  });
  assert.match(monday, /Dernière semaine jouée/);
  assert.match(monday, /data-motw="arsenal-match"/);
  // The last played week stands on its own: no note about the week in progress.
  assert.doesNotMatch(monday, /Aucun match terminé pour l’instant cette semaine/);
  assert.doesNotMatch(monday, /résultats provisoires/);
  // Results more than 14 days old still stand in as the latest played week of the season.
  const later = await overview({
    context: context(),
    now: "2026-11-16T12:00:00Z",
  });
  assert.match(later, /Dernière semaine jouée/);
  assert.match(later, /data-motw="arsenal-match"/);
});

test("legacy home switches Match of the Week and Player of the Week independently when worth showing", async () => {
  const prevMatch = {
    ...arsenal,
    shots: [{ id: "s1", teamId: "t_1gkhxH", minute: 20, xg: 0.4, isGoal: true }],
  };
  const prevPotw = {
    id: "arsenal-match:p_prev",
    playerId: "p_prev",
    matchId: "arsenal-match",
    leagueId: PREMIER,
    season: "2026/2027",
    date: "2026-11-01",
    name: "Prev Star",
    minutes: 90,
    grade: 84,
    gradeZ: 2.9,
    goals: 2,
    assists: 0,
  };
  // Case 1: New week has a PL match WITHOUT shots yet, but a player already has a standout grade (>= 70):
  // Match stays on last week's rich match; Player switches to the new week's player.
  const monNoShots = match(
    "mon-bare",
    PREMIER,
    "2026-11-02",
    { id: "t_a", name: "Everton" },
    { id: "t_b", name: "Wolves" },
    2,
    1,
  );
  const monStar = {
    id: "mon-bare:p_mon",
    playerId: "p_mon",
    matchId: "mon-bare",
    leagueId: PREMIER,
    season: "2026/2027",
    date: "2026-11-02",
    name: "Monday Star",
    minutes: 90,
    grade: 78,
    gradeZ: 2.2,
    goals: 2,
    assists: 0,
  };
  const htmlPlayerOnly = await overview({
    context: context({
      matches: [prevMatch, monNoShots],
      rows: [prevPotw, monStar],
    }),
    now: "2026-11-02T22:00:00Z",
  });
  assert.match(htmlPlayerOnly, /data-motw="arsenal-match"/);
  assert.match(htmlPlayerOnly, /data-potw="mon-bare:p_mon"/);

  // Case 2: New week has a PL match WITH shots, but best player has an ordinary grade (< 70):
  // Match switches to the new week's match; Player keeps last week's star.
  const monRich = {
    ...monNoShots,
    id: "mon-rich",
    shots: [{ id: "s2", teamId: "t_a", minute: 30, xg: 0.3, isGoal: false }],
  };
  const monOrdinary = {
    ...monStar,
    id: "mon-rich:p_ord",
    playerId: "p_ord",
    matchId: "mon-rich",
    name: "Ordinary Mid",
    grade: 63,
    gradeZ: 0.9,
    goals: 0,
  };
  const htmlMatchOnly = await overview({
    context: context({
      matches: [prevMatch, monRich],
      rows: [prevPotw, monOrdinary],
    }),
    now: "2026-11-02T22:00:00Z",
  });
  assert.match(htmlMatchOnly, /data-motw="mon-rich"/);
  assert.match(htmlMatchOnly, /data-potw="arsenal-match:p_prev"/);
});

test("an archive selection displays the historical week and season explicitly", async () => {
  const archived = {
    ...arsenal,
    date: "2026-05-24",
    timeUtc: "2026-05-24T19:00:00Z",
    season: "2025/2026",
  };
  const rendered = await overview({
    context: context({ season: "2025/2026", matches: [archived] }),
    now: "2026-11-06T12:00:00Z",
  });
  assert.match(rendered, /Archives · 2025\/2026/);
  assert.match(rendered, /18.*24.*mai.*2026/);
  assert.match(rendered, /data-motw="arsenal-match"/);
  assert.doesNotMatch(rendered, /résultats provisoires/);
});

const homeSummary = () => ({
  loading: false,
  value: {
    data: {
      period: { start: "2026-10-26", end: "2026-11-01", current: true },
      results: [arsenal],
      featured: arsenal,
      ranks: [],
      tables: [],
      highlights: [],
      leaders: { goals: [], assists: [], clinical: [], wasteful: [] },
      others: [],
      defences: [],
      hasSeasonPlayers: false,
    },
  },
});

test("compact home renders every supplied summary without loading a season", async () => {
  // Define the guarded getters after context() spreads its overrides.
  const f = context({
    compactMode: true,
    manifest: {
      defaultSeason: "2026/2027",
      publicationVersion: "g1",
      seasons: [],
      competitions: [],
    },
    preferences: { favoriteLeagueIds: [PREMIER], onboardingComplete: true },
  });
  Object.defineProperties(f, {
    matches: {
      get() {
        throw Error("bulk matches accessed");
      },
    },
    rows: {
      get() {
        throw Error("bulk appearances accessed");
      },
    },
  });
  const requests = [];
  const html = await overview({
    context: f,
    summary: homeSummary(),
    onRead: (...args) => requests.push(args),
  });
  assert.match(html, /data-motw="arsenal-match"/);
  assert.equal(requests.length, 1);
  assert.equal(requests[0][0], "home");
  assert.equal(requests[0][1].leagues, PREMIER);
  assert.equal(requests[0][1].generation, "g1");
});

test("compact home carries over a cached Sunday week on Monday morning and keeps API failures visible", async () => {
  const f = context({ compactMode: true });
  const sundaySummary = homeSummary();
  sundaySummary.value.data.potw = {
    id: "arsenal-match:p_1",
    playerId: "p_1",
    matchId: "arsenal-match",
    name: "Bukayo Saka",
    grade: 84,
  };
  // Cached Sunday response (latest omitted / false) viewed on Monday morning: keep MOTW & POTW as Dernière semaine jouée.
  const monday = await overview({
    context: f,
    summary: sundaySummary,
    now: "2026-11-02T00:01:00Z",
  });
  assert.match(monday, /data-motw="arsenal-match"/);
  assert.match(monday, /data-potw="arsenal-match:p_1"/);
  assert.match(monday, /Dernière semaine jouée/);
  // An empty cached preceding week still falls back to the empty current week.
  const emptySunday = homeSummary();
  emptySunday.value.data.results = [];
  emptySunday.value.data.featured = null;
  emptySunday.value.data.potw = null;
  const expired = await overview({
    context: f,
    summary: emptySunday,
    now: "2026-11-02T00:01:00Z",
  });
  assert.doesNotMatch(expired, /data-motw/);
  assert.match(expired, /cette semaine/);
  const failed = await overview({
    context: f,
    summary: { loading: false, error: "Publication indisponible" },
  });
  assert.match(failed, /role="alert"/);
  assert.match(failed, /Publication indisponible/);
});

test("compact home shows the latest played week kept by the server", async () => {
  const summary = homeSummary();
  summary.value.data.period = { ...summary.value.data.period, latest: true };
  const kept = await overview({
    context: context({ compactMode: true }),
    summary,
    now: "2026-11-02T00:01:00Z",
  });
  assert.match(kept, /data-motw="arsenal-match"/);
  assert.match(kept, /Dernière semaine jouée/);
});

test("compact home hides a past next fixture even while the summary is retained", async () => {
  const summary = homeSummary();
  summary.value.data.streak = { id: "club", streak: 3 };
  summary.value.data.streakNext = {
    time: Date.parse("2026-11-01T20:00:00Z"),
    fixture: { id: "past-next-fixture" },
  };
  const expired = await overview({
    context: context({ compactMode: true }),
    summary,
  });
  assert.match(expired, /data-streak-next=""/);
  assert.doesNotMatch(expired, /past-next-fixture/);
  summary.value.data.streakNext.time = Date.parse("2026-11-02T20:00:00Z");
  const future = await overview({
    context: context({ compactMode: true }),
    summary,
  });
  assert.match(future, /data-streak-next="past-next-fixture"/);
});

test("home: a common read without favourites, their own read, the five upcoming matches chosen from both", async () => {
  const f = context({
    compactMode: true,
    manifest: { defaultSeason: "2026/2027", publicationVersion: "g1", seasons: [], competitions: [] },
    preferences: { favoriteLeagueIds: [PREMIER], onboardingComplete: true },
  });
  const later = (hours, id, extra = {}) => ({ fixture: { id }, time: Date.parse("2026-11-01T21:00:00Z") + hours * 3_600_000, ...extra });
  const summary = homeSummary();
  summary.value.data.highlights = [later(30, "big", { weight: 9 }), later(40, "small", { weight: 2 })];
  summary.value.data.rules = { places: 5, favouritePlaces: 3, bigCardHours: 48 };
  const personal = {
    loading: false,
    value: {
      data: {
        favourites: [{ teamId: "t_mine01", strength: 1 }],
        upcoming: [later(20, "mine", { favourites: ["t_mine01"] })],
        yourPlayers: [{ playerId: "p_mine01", matches: [], next: null }],
      },
    },
  };
  const requests = [];
  const html = await overview({
    context: f, summary, personal, onRead: (...args) => requests.push(args),
    lists: [{ entries: [{ kind: "clubs", id: "t_mine01" }, { kind: "players", id: "p_mine01" }] }],
  });
  assert.deepEqual(requests.map(([kind]) => kind), ["home", "home-favourites"]);
  assert.equal(requests[0][1].personalTeams, undefined); // the common read stays common
  assert.deepEqual([requests[1][1].personalTeams, requests[1][1].personalPlayers], ["t_mine01", "p_mine01"]);
  assert.match(html, /data-next="mine,big,small"/); // the favourite within 48 h is the big card
  assert.match(html, /data-yours="p_mine01"/);
});

test("home: YourPlayers and AlsoShone share a 50/50 row when both are present, else AlsoShone takes full width", async () => {
  const f = context({
    compactMode: true,
    manifest: { defaultSeason: "2026/2027", publicationVersion: "g1", seasons: [], competitions: [] },
    preferences: { favoriteLeagueIds: [PREMIER], onboardingComplete: true },
  });
  const summary = homeSummary();
  summary.value.data.others = [{ playerId: "p_other1", name: "Other One", grade: 78 }];
  const withPlayers = {
    loading: false,
    value: {
      data: {
        yourPlayers: [{ playerId: "p_mine01", matches: [], next: null }],
      },
    },
  };
  const bothHtml = await overview({
    context: f,
    summary,
    personal: withPlayers,
    lists: [{ entries: [{ kind: "players", id: "p_mine01" }] }],
  });
  assert.match(bothHtml, /<div class="home-span-6"><section data-yours="p_mine01"><\/section><\/div><div class="home-span-6"><section data-also="1"><\/section><\/div>/);

  const withoutPlayersHtml = await overview({
    context: f,
    summary,
    personal: { loading: false, value: { data: { yourPlayers: [] } } },
    lists: [{ entries: [] }],
  });
  assert.doesNotMatch(withoutPlayersHtml, /data-yours=/);
  assert.match(withoutPlayersHtml, /<div class="home-span-12"><section data-also="1"><\/section><\/div>/);
});
