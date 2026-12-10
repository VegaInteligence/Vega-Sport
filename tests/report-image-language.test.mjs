// A report image's language (security port of 10 Dec 2026). Written before the change: the report page named the
// language in its image addresses except for French, and an address without it was drawn in the cookie's language,
// private (src/i18n/cards-server.js, cardCacheHeaders): every request drawn again, the CDN keeping none.
//
// Failure modes and expected outcomes:
//  G1 An image address without its language (an old link, one written by hand) is answered a redirect to the same
//     address naming the visitor's language (their cookie, else French): private, Vary: Cookie, without a read of
//     the API or a drawing. The address it leads to is the public one, the same for everyone.
//  G2 The report page names its language in every image address, French included; what it writes is what the
//     route accepts, for each language, image and season.
import test, { after, before } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import { root } from "./support/render-component.mjs";
import { compileImageRoute } from "./support/report-image-route.mjs";
// A namespace: before the change the module has no reportQuery, and each test fails on its own.
import * as reportData from "../dashboard/frontend/src/server/report-data.js";
import { reportImageUrl } from "../dashboard/frontend/src/services/reports.js";
import { SUPPORTED_LANGUAGES } from "../dashboard/frontend/src/i18n/config.js";

const SITE = "https://site.test";
const PAST = "2025/2026";
const route = await compileImageRoute();
const reportQuery = (url, kind) => {
  assert.equal(typeof reportData.reportQuery, "function", "report-data.js reads a route's query (reportQuery)");
  return reportData.reportQuery(url, kind);
};

// Any read of the API is counted, and fails: none is expected.
let reads = 0;
const realFetch = globalThis.fetch;
const saved = process.env.ORION_API_ORIGIN;
before(() => {
  process.env.ORION_API_ORIGIN = "http://api.test";
  globalThis.fetch = async () => {
    reads++;
    throw new Error("no read expected");
  };
});
after(() => {
  globalThis.fetch = realFetch;
  if (saved === undefined) delete process.env.ORION_API_ORIGIN;
  else process.env.ORION_API_ORIGIN = saved;
});

test("G1 an image address without its language: a redirect to the one naming it, without a read or a drawing", async () => {
  const cases = [
    ["?id=p_aaaaa1&n=1", {}, "/api/rapport/image?id=p_aaaaa1&n=1&lang=fr"],
    ["?id=p_aaaaa1&n=1", { cookie: "vega.lang=en" }, "/api/rapport/image?id=p_aaaaa1&n=1&lang=en"],
    [`?id=t_aaaaa1&n=4&season=${encodeURIComponent(PAST)}`, { cookie: "theme=dark; vega.lang=pt" },
      `/api/rapport/image?id=t_aaaaa1&n=4&season=${encodeURIComponent(PAST)}&lang=pt`],
    [`?id=t_aaaaa1&n=4&season=${PAST}`, { cookie: "vega.lang=xx" }, `/api/rapport/image?id=t_aaaaa1&n=4&season=${encodeURIComponent(PAST)}&lang=fr`],
    ["?id=m_v0792951&n=6", { cookie: "vega.lang=ru" }, "/api/rapport/image?id=m_v0792951&n=6&lang=ru"],
  ];
  for (const [query, headers, location] of cases) {
    const before = { reads, drawn: route.drawn.length };
    const response = await route.GET(new Request(`${SITE}/api/rapport/image${query}`, { headers }));
    assert.equal(response.status, 307, query);
    assert.equal(response.headers.get("location"), location, query);
    assert.match(response.headers.get("cache-control") || "", /^private\b.*no-store/, query);
    assert.match(response.headers.get("vary") || "", /\bCookie\b/i, query);
    assert.deepEqual([reads - before.reads, route.drawn.length - before.drawn], [0, 0], `${query}: no read, no drawing`);
    // The address it leads to names everything the route needs.
    assert.ok(reportQuery(new URL(location, SITE), "image")?.lang, location);
  }
  // Refused before any redirect: a query the site does not write.
  for (const query of ["?id=p_aaaaa1&n=1&junk=1", "?n=1&id=p_aaaaa1", "?id=p_aaaaa1&n=9"]) {
    const response = await route.GET(new Request(`${SITE}/api/rapport/image${query}`));
    assert.equal(response.status, 400, query);
  }
});

test("G2 the page names its language in every image address, French included, as the route accepts it", () => {
  assert.equal(reportImageUrl("m_aaaaa1", 3), "/api/rapport/image?id=m_aaaaa1&n=3");
  assert.equal(reportImageUrl("p_aaaaa1", 2, PAST, "fr"), "/api/rapport/image?id=p_aaaaa1&n=2&season=2025%2F2026&lang=fr");
  for (const season of [undefined, PAST])
    for (const lang of SUPPORTED_LANGUAGES)
      for (const n of [1, 2, 3, 4, 5, 6]) {
        const query = reportQuery(new URL(reportImageUrl("p_aaaaa1", n, season, lang), SITE), "image");
        assert.deepEqual(query && [query.id, query.n, query.season, query.lang], ["p_aaaaa1", n, season || null, lang], `${n} ${season} ${lang}`);
      }
  const page = readFileSync(path.join(root, "dashboard/frontend/src/views/ReportPage.jsx"), "utf8");
  assert.match(page, /reportImageUrl\(report\.id, n, season, lang\)/, "every image names the page's language");
  assert.doesNotMatch(page, /lang !== "fr"/, "French is named too");
});
