// A language cookie that the proxy wrote, and a browser that asks for another language. Written before the code
// (10 December 2026), after a first version of the correction (the page compared the cookie with
// navigator.languages by itself) was found to change the language of every page whose cookie was set alone:
// the E2E suite seeds `vega.lang` that way (directory-hydration N3, ui-polish), and so would any tool.
//
// The facts: until 10 December 2026 the proxy wrote `vega.lang` from the address's country alone, for a year. A
// French speaker at a Dutch address therefore holds `vega.lang=nl`, and the cookie beats everything on a later
// visit. A choice made in the site writes the cookie AND a stored copy (`statarena.language`, applyLanguage);
// the proxy cannot read that copy, the page can.
//
// Failure modes and expected outcomes:
//  A1 The old cookie keeps the wrong language for a year. Expected: where the hosting names a country, a document
//     request whose cookie differs from the browser's language is answered with `vega.lang.ask=<browser language>`
//     (5 minutes), next to the page in the cookie's language; `vega.lang` itself is left alone.
//  A2 No noise: nothing is written when the cookie already says the browser's language, when the browser names
//     none of the 8 languages, on a soft navigation (`RSC: 1`), or on a first visit (no cookie: the proxy writes
//     `vega.lang` as before).
//  A3 Local and E2E runs (no country header) must not change: no `vega.lang.ask` there, whatever the browser.
//  A4 A choice must survive: the page adopts the asked language only when nothing is stored, and only where
//     something can be stored (otherwise a choice could never be told from the proxy's cookie, and the page would
//     be turned back on every load).
//  A5 No loop: the asked language equal to the page's own, or not one of the 8, is not adopted.
//
// Found by the review of 10 December 2026 (same code, same day):
//  A6 A choice is lost when its cookie is. The choice writes the cookie from a script (Safari keeps such a cookie
//     7 days) and a stored copy; once the cookie is gone the proxy writes a new one at once (browser or country),
//     and the page, finding a valid cookie, never looked at the stored choice again: the choice was lost for the
//     year the new cookie lasts. Expected: a stored choice that differs from the page's language is the language
//     to come back to, whether a cookie is there or not; equal to the page's, nothing to do, whatever is asked.
//  A7 « Hosted » was read from the country header alone: an address the hosting cannot place may come with no
//     country at all, and the request was then treated as a local run (French, no cookie, at every visit).
//     Expected: the hosting's own request id (x-vercel-id) says hosted too; the browser's language then decides
//     and is kept. Without either header nothing changes (local runs, the E2E suites).
import test from "node:test";
import assert from "node:assert/strict";
import { compile } from "./support/render-component.mjs";
import * as i18nConfig from "../dashboard/frontend/src/i18n/config.js";
import * as homePrefs from "../dashboard/frontend/src/services/home-bootstrap-preferences.js";

const { LANG_ASK_COOKIE, LANG_COOKIE, languageCorrection, languageToAdopt, resolveLanguage } = i18nConfig;
const SITE = "https://vegasport.vercel.app";

async function loadProxy() {
  const response = (extra) => {
    const set = [];
    return { ...extra, cookiesSet: set, cookies: { set: (name, value, options) => set.push({ name, value, options }) } };
  };
  const NextResponseMock = {
    next: () => response({ headers: new Headers() }),
    redirect: (url, status = 307) => response({ status, headers: new Headers({ location: String(url) }) }),
    rewrite: (url) => response({ status: 200, headers: new Headers({ "x-middleware-rewrite": String(url) }) }),
  };
  const { proxy } = await compile("../proxy.js", {
    "next/server": { NextResponse: NextResponseMock },
    "./src/i18n/config.js": i18nConfig,
    "./src/services/home-bootstrap-preferences.js": homePrefs,
  });
  return proxy;
}
const request = (path, { headers = {}, cookies = {} } = {}) => {
  const nextUrl = new URL(`${SITE}${path}`);
  nextUrl.clone = () => new URL(nextUrl.href);
  return { url: nextUrl.href, nextUrl, headers: new Headers(headers), cookies: { get: (k) => (cookies[k] ? { value: cookies[k] } : undefined) } };
};
const written = (response, name) => response.cookiesSet.filter((cookie) => cookie.name === name);

test("I18N-ASK-1: the proxy tells the page when a cookie and the browser disagree, only where a country is named", async () => {
  const proxy = await loadProxy();
  assert.equal(LANG_ASK_COOKIE, "vega.lang.ask");
  // A1
  const old = proxy(request("/joueurs", { headers: { "x-vercel-ip-country": "NL", "accept-language": "fr-FR,fr;q=0.9,en;q=0.8" }, cookies: { [LANG_COOKIE]: "nl" } }));
  assert.equal(new URL(old.headers.get("x-middleware-rewrite")).pathname, "/loc/nl/joueurs", "the page stays in the cookie's language");
  assert.equal(written(old, LANG_ASK_COOKIE).length, 1);
  assert.equal(written(old, LANG_ASK_COOKIE)[0].value, "fr");
  assert.equal(written(old, LANG_ASK_COOKIE)[0].options.maxAge, 300);
  assert.equal(written(old, LANG_ASK_COOKIE)[0].options.path, "/");
  assert.equal(written(old, LANG_COOKIE).length, 0, "the language cookie itself is left alone");
  // A2
  const cases = [
    ["same language", { headers: { "x-vercel-ip-country": "NL", "accept-language": "nl-NL,nl;q=0.9" }, cookies: { [LANG_COOKIE]: "nl" } }],
    ["browser outside the 8", { headers: { "x-vercel-ip-country": "NL", "accept-language": "ja,zh;q=0.9" }, cookies: { [LANG_COOKIE]: "nl" } }],
    ["no Accept-Language", { headers: { "x-vercel-ip-country": "NL" }, cookies: { [LANG_COOKIE]: "nl" } }],
    ["soft navigation", { headers: { "x-vercel-ip-country": "NL", "accept-language": "fr-FR", rsc: "1" }, cookies: { [LANG_COOKIE]: "nl" } }],
    // A3
    ["no country header", { headers: { "accept-language": "fr-FR,fr;q=0.9" }, cookies: { [LANG_COOKIE]: "nl" } }],
    ["no country header, default browser", { headers: { "accept-language": "en-US,en;q=0.9" }, cookies: { [LANG_COOKIE]: "ru" } }],
  ];
  for (const [label, init] of cases) {
    assert.equal(written(proxy(request("/joueurs", init)), LANG_ASK_COOKIE).length, 0, label);
  }
  const first = proxy(request("/joueurs", { headers: { "x-vercel-ip-country": "NL", "accept-language": "fr-FR,fr;q=0.9" } }));
  assert.equal(written(first, LANG_ASK_COOKIE).length, 0, "a first visit asks nothing");
  assert.equal(written(first, LANG_COOKIE)[0]?.value, "fr", "a first visit writes the browser's language");
});

test("I18N-ASK-2: the page adopts the asked language only in place of a cookie nobody chose", () => {
  // A cookie the proxy wrote: nothing stored, storage works.
  assert.equal(languageToAdopt({ asked: "fr", current: "nl", stored: null, canStore: true }), "fr");
  assert.equal(languageToAdopt({ asked: "pt-BR", current: "en", stored: null, canStore: true }), "pt");
  // A4
  assert.equal(languageToAdopt({ asked: "fr", current: "nl", stored: "nl", canStore: true }), null, "a choice is kept");
  assert.equal(languageToAdopt({ asked: "fr", current: "nl", stored: "de", canStore: true }), null, "any stored choice is kept");
  assert.equal(languageToAdopt({ asked: "fr", current: "nl", stored: null, canStore: false }), null, "nothing can be stored");
  // A5
  assert.equal(languageToAdopt({ asked: "nl", current: "nl", stored: null, canStore: true }), null);
  assert.equal(languageToAdopt({ asked: "ja", current: "nl", stored: null, canStore: true }), null);
  assert.equal(languageToAdopt({ asked: "", current: "nl", stored: null, canStore: true }), null);
  assert.equal(languageToAdopt({ asked: null, current: "nl", stored: null, canStore: true }), null);
  assert.equal(languageToAdopt(), null);
});

test("I18N-ASK-3: a stored choice comes back when the page's language is not it", () => {
  // A6: the cookie was rewritten by the proxy (page nl, choice en), or is absent.
  assert.equal(languageCorrection({ current: "nl", stored: "en", asked: null, canStore: true }), "en");
  assert.equal(languageCorrection({ current: "nl", stored: "en", asked: "fr", canStore: true }), "en", "the choice, not the browser");
  assert.equal(languageCorrection({ current: "fr", stored: "fr", asked: "en", canStore: true }), null, "a choice already shown");
  assert.equal(languageCorrection({ current: "fr", stored: "xx", asked: null, canStore: true }), null, "a stored value outside the 8");
  // Nothing stored: the adoption rule (A1-A5).
  assert.equal(languageCorrection({ current: "nl", stored: null, asked: "fr", canStore: true }), "fr");
  assert.equal(languageCorrection({ current: "nl", stored: null, asked: "fr", canStore: false }), null);
  assert.equal(languageCorrection({ current: "nl", stored: null, asked: null, canStore: true }), null);
  assert.equal(languageCorrection(), null);
});

test("I18N-ASK-4: the hosting's request id says hosted when no country comes with the request", async () => {
  // A7, the rule itself.
  assert.equal(resolveLanguage({ acceptLanguage: "de-DE,de;q=0.9", hosted: true }), "de");
  assert.equal(resolveLanguage({ acceptLanguage: "de-DE,de;q=0.9" }), "fr", "no country, not said hosted: a local run");
  assert.equal(resolveLanguage({ acceptLanguage: "de-DE,de;q=0.9", ipCountry: "NL", hosted: false }), "nl", "said not hosted");
  assert.equal(resolveLanguage({ acceptLanguage: "ja", hosted: true }), "fr", "hosted, no country, a browser outside the 8");
  // A7, the proxy.
  const proxy = await loadProxy();
  const placed = proxy(request("/joueurs", { headers: { "x-vercel-id": "cdg1::abcde-1", "accept-language": "de-DE,de;q=0.9" } }));
  assert.equal(new URL(placed.headers.get("x-middleware-rewrite")).pathname, "/loc/de/joueurs");
  assert.equal(written(placed, LANG_COOKIE)[0]?.value, "de", "the browser's language is kept");
  const old = proxy(request("/joueurs", { headers: { "x-vercel-id": "cdg1::abcde-2", "accept-language": "fr-FR" }, cookies: { [LANG_COOKIE]: "nl" } }));
  assert.equal(written(old, LANG_ASK_COOKIE)[0]?.value, "fr");
  const local = proxy(request("/joueurs", { headers: { "accept-language": "de-DE,de;q=0.9" } }));
  assert.equal(new URL(local.headers.get("x-middleware-rewrite")).pathname, "/loc/fr/joueurs");
  assert.equal(written(local, LANG_COOKIE).length, 0);
});
