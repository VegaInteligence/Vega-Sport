// A competition's and a nation's own page, for search engines. Written before the code (10 December 2026).
// Found in production: of the sitemap's 1,084 addresses, the 145 competitions and the 226 nations all answered
// the directory's page — its title (« Compétitions », « Nations »), its description and its canonical address
// (/competitions, /nations), so an engine drops each of them as a copy of the directory.
//
// Failure modes and expected outcomes:
//  L1 The sitemap names a competition by `?league=`, a filter of the players' pages that /competitions does not
//     read (its view opens `?id=`, src/views/CompetitionsPage.jsx): the address opens the visitor's own
//     competition, not the one named. Expected: `/competitions?id=<id>`, and no `league=` address.
//  L2 A competition's page is served the directory's title and canonical. Expected: a title and a description
//     with its name, in each of the 8 languages, and its own canonical `/competitions?id=<id>`.
//  L3 A nation's page: the same, `/nations?id=<id>`; its name in French where the site has one (« Espagne »).
//  L4 An id the catalogue does not hold (or a catalogue that could not be read): no invented title. Expected:
//     null, so the route answers the directory's own metadata (canonical = the directory).
//  L5 The proxy sends every /competitions and /nations document to the one directory page. Expected: a document
//     with a well-formed id goes to its own static page `/loc/<lang>/<section>/e/<id>`; a soft navigation
//     (`RSC: 1`) and an address without a well-formed id keep the directory page; `?league=` is not an id.
//  L6 The internal address leaks: a direct visit to `/loc/<lang>/competitions/e/<id>` must be sent back to
//     `/competitions?id=<id>` (the same for nations), and the site's own reading of a path (publicPathname)
//     must answer `/competitions` and `/nations` for it — Vercel renders a static page with that internal path.
//  L8 The catalogue could not be read when the page was made (the API slow or down): the name is unknown, but
//     so is whether the id exists. Answering the directory's canonical would tell an engine, for the 5 minutes
//     the page is kept, that this page is a copy of the directory. Expected: its own canonical then; the
//     directory's canonical only when the catalogue was read and does not hold the id.
// Found by the review of 10 December 2026 (every competition's page rendered on the branch's build):
//  L9 The server took the manifest's 145 competitions for the catalogue, but the page only opens a competition
//     the season holds, a cup the cup index answers to by its canonical id, or the World Cup. 22 addresses of
//     the sitemap (UEFA Euro, l_v0000339…) carried a title of their own over « Compétition inconnue ou
//     indisponible ». Expected: the server's catalogue is the page's (the same mergeCupCatalog and
//     findCompetition): such an id has no name, the directory's canonical, and leaves the sitemap; a manifest
//     that gives no chunks for the season, or a cup index that could not be read, proves nothing against an id.
//  L10 « Classement » was promised for every competition; cups, super cups and friendlies have no table (59
//     pages of 145 show one). Expected: the standings wording only where the page itself asks for a table
//     (SPORTSCORE_LEAGUES); elsewhere « Matchs et résultats », and no « clubs » for national teams' competitions.
//  L11 Three « Premier League », three « Serie A »: the same title for different pages. Expected: the country
//     in the page's language after a name another competition of the catalogue shares; nothing after a unique one.
//  L12 A nation's name: the home nations stayed in English in six languages (their code is not a region's), a
//     team of the past took its successor's name outside French (West Germany → « Germany », the same title as
//     Germany's page), and the region table names DR Congo « Congo - Kinshasa ». Expected: the site's own names
//     for the home nations, a past team's own name, « DR Congo » as football says it; no two teams one title.
//  L13 The page is made with the id alone. An address that also asks for an edition, a view, a team or a season
//     was drawn for the id first (this season, « Classement », six reads nobody asked), then replaced by what
//     it asks (review of 10 December 2026, traced). Expected: such an address keeps the directory's page, as
//     before: its skeleton, then the asked view and only its reads. `focus` changes nothing the page is made of.
//  L14 /loc/<lang>/competitions/e/% : decodeURIComponent threw in the proxy and the answer was a 500. Expected:
//     the redirect to the public section, without the id.
//  L16 The title named a competition by the manifest's entry while the page's heading names the catalogue's: the
//     French World Cup page was titled « World Cup » over the heading « Coupe du monde », and seven cups found by
//     the cup index the same (review of 10 December 2026). Expected: the title names what the page draws.
//  L7 A competition or a nation must not become « an entity page » for the bars (routeEntitySegment): only a
//     player's, a club's and a match's page are, and the phone's top bar depends on it.
import test from "node:test";
import assert from "node:assert/strict";
import { compile } from "./support/render-component.mjs";
import * as i18nConfig from "../dashboard/frontend/src/i18n/config.js";
import * as homePrefs from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";
import { publicPathname, routeEntitySegment } from "../dashboard/frontend/src/services/route-data.js";
import { buildSitemapEntries } from "../dashboard/frontend/src/server/seo.js";
import {
  listingCanonical,
  listingDetails,
  listingMetadata,
  listingName,
  sitemapCompetitions,
} from "../dashboard/frontend/src/server/seo-listing.js";
import { SPORTSCORE_LEAGUES } from "../dashboard/frontend/src/services/sportscore-standings.js";
import { findCompetition, mergeCupCatalog } from "../dashboard/frontend/src/services/cup-catalog.js";

const SITE = "https://vegasport.vercel.app";
const LANGS = ["fr", "en", "es", "de", "it", "nl", "pt", "ru"];

async function loadProxy() {
  const NextResponseMock = {
    next: () => ({ headers: new Headers(), cookies: { set: () => {} } }),
    redirect: (url, status = 307) => ({ status, headers: new Headers({ location: String(url) }), cookies: { set: () => {} } }),
    rewrite: (url) => ({ status: 200, headers: new Headers({ "x-middleware-rewrite": String(url) }), cookies: { set: () => {} } }),
  };
  const { proxy } = await compile("../proxy.js", {
    "next/server": { NextResponse: NextResponseMock },
    "./src/i18n/config.js": i18nConfig,
    "./src/services/home-bootstrap-preferences.js": homePrefs,
  });
  return proxy;
}
const makeReq = (rawUrl, { headers = {}, cookies = {} } = {}) => {
  const nextUrl = new URL(rawUrl);
  nextUrl.clone = () => new URL(nextUrl.href);
  return { url: rawUrl, nextUrl, headers: new Headers(headers), cookies: { get: (k) => (cookies[k] ? { value: cookies[k] } : undefined) } };
};
const rewritten = (response) => new URL(response.headers.get("x-middleware-rewrite")).pathname;

test("SEO-L1: the sitemap names a competition by the parameter its page reads", () => {
  const urls = buildSitemapEntries({
    baseUrl: "https://site.test",
    competitions: [{ id: "l_3FJFUl" }, { id: "bad_id" }],
    nations: [{ id: "t_486gYN" }],
  }).map((entry) => entry.url);
  assert.ok(urls.includes("https://site.test/competitions?id=l_3FJFUl"));
  assert.ok(urls.includes("https://site.test/nations?id=t_486gYN"));
  assert.equal(urls.filter((url) => url.includes("league=")).length, 0);
  assert.equal(urls.filter((url) => url.includes("bad_id")).length, 0);
});

test("SEO-L2/L3: a competition's and a nation's page have their own title, description and canonical, in 8 languages", () => {
  for (const lang of LANGS) {
    const competition = listingMetadata("competitions", "l_3FJFUl", "Ligue 1", lang);
    assert.ok(competition.title.startsWith("Ligue 1 — "), `${lang}: ${competition.title}`);
    assert.ok(competition.description.includes("Ligue 1"), lang);
    assert.equal(competition.alternates.canonical, "/competitions?id=l_3FJFUl");
    assert.equal(competition.openGraph.url, "/competitions?id=l_3FJFUl");
    assert.ok(competition.openGraph.title.includes("Ligue 1"));
    assert.equal(competition.openGraph.locale, i18nConfig.LANGUAGE_META[lang].ogLocale);
    const nation = listingMetadata("nations", "t_486gYN", "Spain", lang);
    const shown = { fr: "Espagne", en: "Spain", es: "España", de: "Spanien", it: "Spagna", nl: "Spanje", pt: "Espanha", ru: "Испания" }[lang];
    assert.ok(nation.title.startsWith(`${shown} — `), `${lang}: ${nation.title}`);
    assert.ok(nation.description.includes(shown), lang);
    assert.equal(nation.alternates.canonical, "/nations?id=t_486gYN");
  }
  // One wording per language: no title of one language served in another.
  const titles = new Set(LANGS.map((lang) => listingMetadata("competitions", "l_3FJFUl", "Ligue 1", lang).title));
  assert.equal(titles.size, LANGS.length);
});

test("SEO-L4: no name, no invented title", () => {
  assert.equal(listingMetadata("competitions", "l_3FJFUl", null, "fr"), null);
  assert.equal(listingMetadata("competitions", "", "Ligue 1", "fr"), null);
  assert.equal(listingMetadata("nations", "t_486gYN", "", "en"), null);
  assert.equal(listingMetadata("clubs", "t_486gYN", "Spain", "en"), null);
  const bootstrap = {
    state: { season: "2026/2027" },
    resources: {
      manifest: { competitions: [{ id: "l_3FJFUl", name: "Ligue 1" }] },
      "nations:2026/2027": { nations: [{ id: "t_486gYN", name: "Spain" }] },
    },
  };
  assert.equal(listingName("competitions", "l_3FJFUl", bootstrap), "Ligue 1");
  assert.equal(listingName("competitions", "l_000000", bootstrap), null);
  assert.equal(listingName("nations", "t_486gYN", bootstrap), "Spain");
  assert.equal(listingName("nations", "t_000000", bootstrap), null);
  assert.equal(listingName("nations", "t_486gYN", null), null);
});

test("SEO-L5: a document with a well-formed id goes to its own static page; the rest keeps the directory", async () => {
  const proxy = await loadProxy();
  const headers = { "x-vercel-ip-country": "FR" };
  const cookies = { "vega.lang": "fr" };
  const cold = (path) => rewritten(proxy(makeReq(`${SITE}${path}`, { headers, cookies })));
  const soft = (path) => rewritten(proxy(makeReq(`${SITE}${path}`, { headers: { ...headers, rsc: "1" }, cookies })));
  assert.equal(cold("/competitions?id=l_3FJFUl"), "/loc/fr/competitions/e/l_3FJFUl");
  assert.equal(cold("/competitions?id=l_v0000012&focus=all"), "/loc/fr/competitions/e/l_v0000012");
  assert.equal(cold("/competitions?id=l_v0000012&utm_source=x"), "/loc/fr/competitions/e/l_v0000012");
  // L13: what the page is not made with keeps the directory's page.
  for (const extra of ["view=matchs", "edition=2023%2F2024", "team=t_486gYN", "season=2025%2F2026", "edition=2023%2F2024&view=matchs"]) {
    assert.equal(cold(`/competitions?id=l_3FJFUl&${extra}`), "/loc/fr/competitions", extra);
  }
  assert.equal(cold("/competitions?season=2026%2F2027&focus=europe&id=l_3FJFUl"), "/loc/fr/competitions");
  assert.equal(cold("/nations?id=t_486gYN&season=2024%2F2025"), "/loc/fr/nations");
  assert.equal(cold("/nations?id=t_486gYN&nationView=matchs"), "/loc/fr/nations");
  assert.equal(cold("/competitions?id=l_3FJFUl&view="), "/loc/fr/competitions/e/l_3FJFUl", "an empty parameter asks nothing");
  assert.equal(cold("/nations?id=t_486gYN"), "/loc/fr/nations/e/t_486gYN");
  assert.equal(soft("/competitions?id=l_3FJFUl"), "/loc/fr/competitions");
  assert.equal(soft("/nations?id=t_486gYN"), "/loc/fr/nations");
  assert.equal(cold("/competitions"), "/loc/fr/competitions");
  assert.equal(cold("/nations"), "/loc/fr/nations");
  assert.equal(cold("/competitions?league=l_3FJFUl"), "/loc/fr/competitions");
  assert.equal(cold("/competitions?id=worldcup"), "/loc/fr/competitions");
  assert.equal(cold("/competitions?id=t_486gYN"), "/loc/fr/competitions");
  assert.equal(cold("/nations?id=l_3FJFUl"), "/loc/fr/nations");
  assert.equal(cold("/nations?id=../x"), "/loc/fr/nations");
  const english = rewritten(proxy(makeReq(`${SITE}/nations?id=t_486gYN`, { headers, cookies: { "vega.lang": "en" } })));
  assert.equal(english, "/loc/en/nations/e/t_486gYN");
});

test("SEO-L6/L7: the internal address never shows, and stays a directory for the bars", async () => {
  const proxy = await loadProxy();
  for (const [internal, publicPath, id] of [
    ["/loc/fr/competitions/e/l_3FJFUl", "/competitions", "l_3FJFUl"],
    ["/loc/en/nations/e/t_486gYN", "/nations", "t_486gYN"],
  ]) {
    const response = proxy(makeReq(`${SITE}${internal}`));
    assert.equal(response.status, 307);
    const location = new URL(response.headers.get("location"));
    assert.equal(location.pathname, publicPath);
    assert.equal(location.searchParams.get("id"), id);
    assert.equal(publicPathname(internal), publicPath);
    assert.equal(routeEntitySegment(internal), null);
  }
  // L14: a segment that is not valid percent-encoding is not an id; the section is answered, not a 500.
  for (const [internal, publicPath] of [
    ["/loc/fr/competitions/e/%", "/competitions"],
    ["/loc/fr/nations/e/%E0%A4%A", "/nations"],
    ["/loc/fr/joueurs/e/%", "/joueurs"],
  ]) {
    const response = proxy(makeReq(`${SITE}${internal}`));
    assert.equal(response.status, 307, internal);
    const location = new URL(response.headers.get("location"));
    assert.equal(location.pathname, publicPath);
    assert.equal(location.searchParams.get("id"), null);
  }
  // Unchanged: the three entity pages.
  assert.equal(publicPathname("/loc/fr/joueurs/e/p_2e0FPo"), "/joueurs");
  assert.deepEqual(routeEntitySegment("/loc/fr/clubs/e/t_32jSEF"), { id: "t_32jSEF", season: "" });
});

test("SEO-L8: a catalogue that could not be read never makes a page a copy of the directory", () => {
  const read = {
    state: { season: "2026/2027" },
    resources: {
      manifest: { competitions: [{ id: "l_3FJFUl", name: "Ligue 1" }] },
      "nations:2026/2027": { nations: [{ id: "t_486gYN", name: "Spain" }] },
    },
  };
  // Read, and it holds the id: its own address.
  assert.equal(listingCanonical("competitions", "l_3FJFUl", read), "/competitions?id=l_3FJFUl");
  assert.equal(listingCanonical("nations", "t_486gYN", read), "/nations?id=t_486gYN");
  // Read, and it does not hold the id: the directory.
  assert.equal(listingCanonical("competitions", "l_000000", read), "/competitions");
  assert.equal(listingCanonical("nations", "t_000000", read), "/nations");
  // Not read (no bootstrap, no manifest, no nations for the season, an empty list): its own address.
  for (const unread of [null, {}, { resources: {} }, { state: { season: "2026/2027" }, resources: { manifest: {} } }, { state: { season: "2026/2027" }, resources: { manifest: { competitions: [] }, "nations:2026/2027": { nations: [] } } }]) {
    assert.equal(listingCanonical("competitions", "l_3FJFUl", unread), "/competitions?id=l_3FJFUl");
    assert.equal(listingCanonical("nations", "t_486gYN", unread), "/nations?id=t_486gYN");
  }
  // No id, or another kind: the directory, or nothing.
  assert.equal(listingCanonical("competitions", "", read), "/competitions");
  assert.equal(listingCanonical("clubs", "t_486gYN", read), null);
});

// The live shapes, cut down (manifest of 10 December 2026; /api/cup-index?kind=supplemental).
const SEASON = "2026/2027";
const CATALOGUE = {
  seasons: [
    { id: SEASON, chunks: [{ leagueId: "l_3FJFUl" }, { leagueId: "l_4WFCIZ" }, { leagueId: "l_2Mh0jT" }, { leagueId: "l_v0000180" }] },
    { id: "2025/2026", chunks: [{ leagueId: "l_v0000339" }] },
  ],
  competitions: [
    { id: "l_3FJFUl", name: "Ligue 1", country: "FRA" },
    { id: "l_4WFCIZ", name: "Premier League", country: "ENG" },
    { id: "l_2Mh0jT", name: "Premier League", country: "RUS" },
    { id: "l_v0000180", name: "Coupe de France", country: "FRA" },
    { id: "l_v0000339", name: "UEFA Euro", country: "UEFA" }, // no chunk this season, no cup answers to it
    { id: "l_v0000089", name: "Copa del Rey", country: "ESP" }, // no chunk: the cup index answers to it
    { id: "l_1XLtP0", name: "World Cup", country: "INT" }, // no chunk: the World Cup always opens
  ],
};
const CUPS = {
  meta: {},
  competitions: [
    { name: "Copa del Rey", folder: "ESP_CUP_copa-del-rey", season: SEASON, tables: { results: { rows: 134 }, fixtures: { rows: 34 } }, country_code: "ESP", competition_id: "l_v0000089" },
  ],
};
const SEASON_HELD = new Set(CATALOGUE.seasons[0].chunks.map((chunk) => chunk.leagueId));
const withCups = { state: { season: SEASON }, resources: { manifest: CATALOGUE, "supplemental-cup-index": CUPS } };

test("SEO-L9: the server's catalogue is the one the page can open", () => {
  assert.equal(listingName("competitions", "l_3FJFUl", withCups), "Ligue 1");
  // L16: the name the page draws: its catalogue's entry (CompetitionsPage: findCompetition over mergeCupCatalog).
  const drawn = (id) => findCompetition(mergeCupCatalog(CATALOGUE.competitions.filter((c) => SEASON_HELD.has(c.id)), CUPS, null), id)?.name;
  assert.ok(drawn("l_v0000089") && drawn("l_1XLtP0"), "the fixture's premise");
  assert.equal(listingName("competitions", "l_v0000089", withCups), drawn("l_v0000089"), "a cup by its canonical id, under the page's name");
  assert.equal(listingName("competitions", "l_1XLtP0", withCups), drawn("l_1XLtP0"));
  assert.notEqual(listingName("competitions", "l_1XLtP0", withCups), "World Cup", "the manifest's name is not the one the page draws");
  assert.equal(listingName("competitions", "l_v0000339", withCups), null, "no chunk this season, no cup: the page says unknown");
  assert.equal(listingCanonical("competitions", "l_v0000339", withCups), "/competitions");
  assert.equal(listingCanonical("competitions", "l_v0000089", withCups), "/competitions?id=l_v0000089");
  assert.equal(listingCanonical("competitions", "l_1XLtP0", withCups), "/competitions?id=l_1XLtP0");
  assert.deepEqual(
    sitemapCompetitions(CATALOGUE, SEASON, { supplemental: CUPS }).map((c) => c.id),
    ["l_3FJFUl", "l_4WFCIZ", "l_2Mh0jT", "l_v0000180", "l_v0000089", "l_1XLtP0"],
  );
  // The cup index could not be read: nothing is proved against an id the season does not hold.
  const noCups = { state: { season: SEASON }, resources: { manifest: CATALOGUE } };
  assert.equal(listingName("competitions", "l_v0000089", noCups), null);
  assert.equal(listingCanonical("competitions", "l_v0000089", noCups), "/competitions?id=l_v0000089");
  assert.equal(listingName("competitions", "l_3FJFUl", noCups), "Ligue 1");
  assert.ok(sitemapCompetitions(CATALOGUE, SEASON, {}).some((c) => c.id === "l_v0000339"), "unread: the sitemap keeps what it had");
  // A manifest that gives no chunks for the season cannot tell: every competition it names is kept.
  const noSeasons = { state: { season: SEASON }, resources: { manifest: { competitions: CATALOGUE.competitions }, "supplemental-cup-index": CUPS } };
  assert.equal(listingName("competitions", "l_v0000339", noSeasons), "UEFA Euro");
  assert.equal(sitemapCompetitions({ competitions: CATALOGUE.competitions }, SEASON, { supplemental: CUPS }).length, 7);
  assert.deepEqual(sitemapCompetitions(null, SEASON, {}), []);
});

test("SEO-L10: standings are promised only where the page asks for a table", () => {
  assert.ok(SPORTSCORE_LEAGUES.l_3FJFUl && !SPORTSCORE_LEAGUES.l_v0000180, "the fixture's premise");
  assert.equal(listingDetails("competitions", "l_3FJFUl", withCups, "fr").standings, true);
  assert.equal(listingDetails("competitions", "l_v0000180", withCups, "fr").standings, false);
  // The World Cup has groups and a bracket, and no clubs: the page's tabs are « Tableau | Groupes | Matchs ».
  assert.ok(SPORTSCORE_LEAGUES.l_1XLtP0, "the fixture's premise: the map holds it");
  assert.equal(listingDetails("competitions", "l_1XLtP0", withCups, "en").standings, false);
  const word = { fr: "classement", en: "standings", es: "clasificación", de: "tabelle", it: "classifica", nl: "stand", pt: "classificação", ru: "таблица" };
  const clubs = { fr: "clubs", en: "clubs", es: "clubes", de: "klubs", it: "club", nl: "clubs", pt: "clubes", ru: "клубы" };
  const titles = new Set();
  for (const lang of LANGS) {
    const league = listingMetadata("competitions", "l_3FJFUl", "Ligue 1", lang, { standings: true });
    const cup = listingMetadata("competitions", "l_v0000180", "Coupe de France", lang, { standings: false });
    const plain = listingMetadata("competitions", "l_v0000180", "Coupe de France", lang);
    assert.ok(league.title.toLowerCase().includes(word[lang]), `${lang}: ${league.title}`);
    assert.ok(league.description.toLowerCase().includes(word[lang]), `${lang}: ${league.description}`);
    for (const text of [cup.title, cup.description, plain.title, plain.description]) {
      assert.ok(!text.toLowerCase().includes(word[lang]), `${lang}: « ${text} » promises a table`);
      assert.ok(!text.toLowerCase().split(/[^\p{L}]+/u).includes(clubs[lang]), `${lang}: « ${text} » promises clubs`);
    }
    assert.ok(cup.title.startsWith("Coupe de France — ") && cup.description.includes("Coupe de France"), lang);
    titles.add(cup.title);
  }
  assert.equal(titles.size, LANGS.length, "one wording per language");
});

test("SEO-L11: a name two competitions share carries its country", () => {
  assert.equal(listingDetails("competitions", "l_3FJFUl", withCups, "en").qualifier, null);
  assert.equal(listingDetails("competitions", "l_4WFCIZ", withCups, "en").qualifier, "England");
  assert.equal(listingDetails("competitions", "l_4WFCIZ", withCups, "fr").qualifier, "Angleterre");
  assert.equal(listingDetails("competitions", "l_2Mh0jT", withCups, "de").qualifier, "Russland");
  const english = listingMetadata("competitions", "l_4WFCIZ", "Premier League", "en", listingDetails("competitions", "l_4WFCIZ", withCups, "en"));
  const russian = listingMetadata("competitions", "l_2Mh0jT", "Premier League", "en", listingDetails("competitions", "l_2Mh0jT", withCups, "en"));
  assert.ok(english.title.startsWith("Premier League (England) — "), english.title);
  assert.ok(russian.title.startsWith("Premier League (Russia) — "), russian.title);
  assert.notEqual(english.title, russian.title);
  assert.notEqual(english.description, russian.description);
  assert.equal(english.alternates.canonical, "/competitions?id=l_4WFCIZ");
  // The same competition under two sources (the collected cup, no country, and its archive) is not two
  // competitions: a qualifier needs two different countries, and the competition's own.
  const twice = {
    state: { season: SEASON },
    resources: {
      manifest: {
        competitions: [
          { id: "l_v0000180", name: "Coupe de France", country: null },
          { id: "l_3FJFUl", name: "Ligue 1", country: "FRA" },
          { id: "l_9aaaaa", name: "Ligue 1", country: "FRA" },
        ],
      },
    },
  };
  assert.equal(listingDetails("competitions", "l_v0000180", twice, "en").qualifier, null, "the archive's « Coupe de France » is the same cup");
  assert.equal(listingDetails("competitions", "l_3FJFUl", twice, "en").qualifier, null, "the same country says nothing more");
  // Nothing known about the id: no qualifier, no table.
  assert.deepEqual(listingDetails("competitions", "l_000000", withCups, "en"), { standings: false, qualifier: null });
  assert.deepEqual(listingDetails("nations", "t_486gYN", withCups, "en"), { standings: false, qualifier: null });
});

test("SEO-L12: a nation's name in the page's language; no two teams one title", () => {
  const shown = (name, lang) => listingMetadata("nations", "t_000001", name, lang).title.split(" — ")[0];
  const england = { fr: "Angleterre", en: "England", es: "Inglaterra", de: "England", it: "Inghilterra", nl: "Engeland", pt: "Inglaterra", ru: "Англия" };
  const congo = { fr: "RD Congo", en: "DR Congo", es: "RD Congo", de: "DR Kongo", it: "RD Congo", nl: "DR Congo", pt: "RD Congo", ru: "ДР Конго" };
  for (const lang of LANGS) {
    assert.equal(shown("England", lang), england[lang], lang);
    assert.equal(shown("Congo DR", lang), congo[lang], lang);
    assert.equal(shown("West Germany", lang), lang === "fr" ? "Allemagne de l’Ouest" : "West Germany", lang);
    assert.equal(shown("Soviet Union", lang), lang === "fr" ? "URSS" : "Soviet Union", lang);
    const teams = ["Germany", "West Germany", "East Germany", "Russia", "Soviet Union", "Czech Republic", "Czechoslovakia", "Netherlands", "Dutch East Indies", "Congo DR", "Zaire"];
    assert.equal(new Set(teams.map((name) => shown(name, lang))).size, teams.length, `${lang}: ${teams.map((name) => shown(name, lang)).join(", ")}`);
  }
  assert.equal(shown("Northern Ireland", "de"), "Nordirland");
  assert.equal(shown("Scotland", "es"), "Escocia");
  assert.equal(shown("Wales", "it"), "Galles");
});
