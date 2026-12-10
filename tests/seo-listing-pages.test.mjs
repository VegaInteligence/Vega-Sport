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
//  L7 A competition or a nation must not become « an entity page » for the bars (routeEntitySegment): only a
//     player's, a club's and a match's page are, and the phone's top bar depends on it.
import test from "node:test";
import assert from "node:assert/strict";
import { compile } from "./support/render-component.mjs";
import * as i18nConfig from "../dashboard/frontend/src/i18n/config.js";
import * as homePrefs from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";
import { publicPathname, routeEntitySegment } from "../dashboard/frontend/src/services/route-data.js";
import {
  buildSitemapEntries,
  listingCanonical,
  listingMetadata,
  listingName,
} from "../dashboard/frontend/src/server/seo.js";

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
  assert.equal(cold("/competitions?id=l_v0000012&view=matchs"), "/loc/fr/competitions/e/l_v0000012");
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
