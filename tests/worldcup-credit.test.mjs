// The credit of an archived World Cup match (src/components/WorldCupArchiveMatch.jsx): the source's link comes from the
// API's data (GET /api/worldcup/matches/{key}, credit.url, today https://github.com/jfjelstul/worldcup). Security port
// of 10 Dec 2026 (audit of 23 Nov 2026); written before the change, when the page linked whatever address it was given.
//
// Failure modes and expected outcomes:
//  W1 A credit address over https to github.com is a link, as today.
//  W2 Any other address (javascript:, data:, http:, another host, a host that only starts or ends like github.com,
//     credentials, a port, no address, not a string): no link, the source's name as plain text, the licence's link
//     and the rest of the credit unchanged.
import test from "node:test";
import assert from "node:assert/strict";
import { React, compile, renderToStaticMarkup } from "./support/render-component.mjs";
import * as nationalFlags from "../dashboard/frontend/src/services/national-flags.js";
import * as worldcupMatches from "../dashboard/frontend/src/services/worldcup-matches.js";

// Before the change the helper does not exist: its own test fails, the page's are still run.
const credit = await import("../dashboard/frontend/src/services/worldcup-credit.js").catch(() => ({}));
const GITHUB = "https://github.com/jfjelstul/worldcup";
const REFUSED = [
  "javascript:alert(document.domain)",
  "JavaScript:alert(1)",
  "data:text/html,<script>alert(1)</script>",
  "http://github.com/jfjelstul/worldcup",
  "https://evil.example/worldcup",
  "https://github.com.evil.example/jfjelstul/worldcup",
  "https://evilgithub.com/x",
  "https://user:secret@github.com/jfjelstul/worldcup",
  "https://github.com:8443/jfjelstul/worldcup",
  "//github.com/jfjelstul/worldcup",
  "/relative/path",
  "not an address",
  "",
  null,
  undefined,
  42,
  { href: GITHUB },
];

test("W1 W2 the helper: a GitHub address over https, nothing else", () => {
  assert.equal(typeof credit.creditHref, "function", "src/services/worldcup-credit.js exports creditHref");
  assert.equal(credit.creditHref(GITHUB), GITHUB);
  assert.equal(credit.creditHref("https://github.com/jfjelstul/worldcup/tree/master/data-csv"), "https://github.com/jfjelstul/worldcup/tree/master/data-csv");
  assert.equal(credit.creditHref("https://GitHub.com/jfjelstul/worldcup"), GITHUB);
  for (const url of REFUSED) assert.equal(credit.creditHref(url), null, String(url));
});

const e = React.createElement;
async function page(url) {
  const match = {
    key: "M-1998-64", edition: 1998, stage: "Final", group: null, date: "1998-07-12", time: null,
    home: { name: "Brazil", manager: null }, away: { name: "France", manager: null }, score: [0, 3],
    penalties: null, extraTime: false, stadium: { name: "Stade de France", city: "Saint-Denis" }, referee: null,
    lineups: { home: [], away: [] }, events: [], kicks: [],
    credit: { name: "The Fjelstul World Cup Database", url, license: "CC-BY-SA 4.0" },
  };
  const { default: WorldCupArchiveMatch } = await compile("components/WorldCupArchiveMatch.jsx", {
    "./BackLink.jsx": { __esModule: true, default: ({ href, label }) => e("a", { href }, label) },
    "./UI.jsx": { Empty: ({ children }) => e("p", null, children), Skeleton: () => null },
    "./NationalFlag.jsx": { __esModule: true, default: () => null },
    "../hooks/FootballContext.jsx": { useFootballData: () => ({ href: (path) => path }) },
    "../services/national-flags.js": nationalFlags,
    "../services/cup-catalog.js": { WORLD_CUP_ARCHIVE_ID: "l_archive", WORLD_CUP_ID: "l_worldcup" },
    "../services/worldcup-matches.js": { ...worldcupMatches, useWorldCupMatch: () => ({ value: match, loading: false }) },
    "../services/worldcup-credit.js": credit,
  });
  const html = renderToStaticMarkup(e(WorldCupArchiveMatch, { matchKey: "M-1998-64" }));
  return html.slice(html.indexOf('<p class="wcm-credit">'));
}

test("W1 the page links the source on GitHub", async () => {
  const html = await page(GITHUB);
  assert.match(html, /<a href="https:\/\/github\.com\/jfjelstul\/worldcup">The Fjelstul World Cup Database<\/a>/);
  assert.match(html, /<a href="https:\/\/creativecommons\.org\/licenses\/by-sa\/4\.0\/legalcode">CC-BY-SA 4\.0<\/a>/);
});

test("W2 the page names any other source without a link", async () => {
  for (const url of REFUSED.filter((u) => typeof u === "string" || u == null)) {
    const html = await page(url);
    assert.match(html, /The Fjelstul World Cup Database/, String(url));
    assert.doesNotMatch(html, /<a\b[^>]*>The Fjelstul World Cup Database<\/a>/, `${url}: no link`);
    assert.equal((html.match(/<a\b/g) || []).length, 1, `${url}: the licence's link alone`);
    assert.doesNotMatch(html, /javascript:|data:text|evil|secret/i, String(url));
    assert.match(html, /© 2023/);
  }
});
