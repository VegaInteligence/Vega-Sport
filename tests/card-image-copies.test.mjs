// The portraits and crests of the report and Open Graph cards (src/server/safe-card-image.js, used by /api/rapport/image
// and /api/og). Written before the change: since 6 Dec 2026 (OPT-1D) the fetcher reads only Vega's own origins, and most
// portraits and crests of the API's data are on the provider's CDN (cdn.pitchapi.dev), so the cards drew initials. On
// 10 Dec every one of 1,102 provider images of the published seasons had a copy on the API's origin, the same bytes,
// at the address its file name gives (the file is named by the SHA-256 of its bytes): the pages already show that copy
// (src/services/resolved-media.js). The cards now read it too, and never the provider. A UEFA club's crest (about 1% of
// the addresses) has a copy too, but only the API can name it: the pages ask GET /api/assets, which answers a redirect.
//
// Failure modes and expected outcomes (the network replaced by a fetcher that records what it is asked):
//  C1 A provider's portrait or crest (players, teams; WebP, PNG, JPEG): one read, of its copy on the API's origin
//     (data/sources/v2/images/<hash>.<ext>), redirects refused; the card gets a PNG data URL.
//  C2 A reference to an image Vega packed itself (media.vega.invalid/sha256/<hash>.<ext>): read from its copy the same way.
//  C3 The copy's answer passes the same guards: a missing copy (403 or 404), an SVG sent as a WebP, a length over the
//     cap give no image (the card draws the initials), and the provider is never asked instead.
//  C4 Nothing is fetched for an address outside the site's image gate (src/services/image-source.js): another or a
//     look-alike host, a port, credentials, http, the other forms of a known provider's address, anything else.
//  C5 Only the hash and the extension of a provider's address reach the address read; an address already on the API's
//     or the site's origin is read as it is.
//  C6 An address the gate accepts but whose name gives no copy (a UEFA club's crest, a Wikimedia or TheSports image, a
//     provider file named otherwise): the API is asked once where the copy is, at the address the pages ask, with the
//     site's key; its redirect (301, 302, 303, 307 or 308; a Location relative to the address asked is resolved against
//     it) is read, not followed; then that copy alone is read, redirects refused, within the same time budget. The
//     address asked carries the source as the value of its one parameter, nothing else.
//  C7 The API's answer is checked: a redirect anywhere but to a content-addressed copy on the API's origin (another host,
//     also protocol-relative, http, credentials, a query, a fragment, another path, an SVG, a hidden segment, another
//     port), a 404, a 200, a redirect without a Location: no image, and nothing is read after that answer.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { API_ORIGIN } from "../dashboard/frontend/src/api-origin.js";
import { MAX_IMAGE_BYTES, fetchCardImageDataUrl } from "../dashboard/frontend/src/server/safe-card-image.js";

const sharp = createRequire(new URL("../dashboard/package.json", import.meta.url))("sharp");
// Real file names of the API's data (10 Dec 2026): D. Rice's portrait and Arsenal's crest; AF Elbasani's UEFA crest and the
// copy the API names for it.
const RICE = "842a90e25d9c6e84c7fd8268f7e9ae0769b95f18bc9b79269542a50eb8d4ecb5";
const ARSENAL = "cc89aa6a111b43694223ca0506940e05f825369c259a6c8bf4ab8cf8b080a05b";
const UEFA = "https://img.uefa.com/imgml/TP/teams/logos/70x70/50048.png";
const UEFA_COPY_HASH = "20731d9f520ab8cc473e6ae19ac64bac7d36f05bd341f9183054f97834967a6d";
const COPY = `${API_ORIGIN}/data/sources/v2/images/`;
const ASSETS = `${API_ORIGIN}/api/assets?url=`;
const KEY = "k".repeat(40);
const TYPE = { webp: "image/webp", png: "image/png", jpeg: "image/jpeg" };
const raster = (format) => sharp({ create: { width: 8, height: 8, channels: 3, background: "#c00" } })[format]().toBuffer();

/** A fetcher answering `respond(url)`; `calls` lists what it was asked (address and redirect mode), `seen` the key
 * header and the abort signal of each call. */
function recording(respond) {
  const calls = [];
  const seen = [];
  const fetcher = async (url, options) => {
    calls.push({ url: String(url), redirect: options?.redirect });
    seen.push({ key: new Headers(options?.headers).get("x-vega-edge-key"), signal: options?.signal });
    return respond(String(url));
  };
  return { calls, seen, fetcher };
}
const image = async (format) => {
  const bytes = await raster(format);
  return () => new Response(bytes, { headers: { "content-type": TYPE[format] } });
};
const redirect = (location, status = 307) => () => new Response(null, { status, headers: location == null ? {} : { location } });
/** The API's /api/assets answers `answer()`; any other address answers a PNG. */
const api = async (answer) => {
  const png = await image("png");
  return (url) => (url.startsWith(ASSETS) ? answer() : png());
};

test("C1 a provider's portrait or crest is read from its copy on the API's origin", async () => {
  for (const [source, copy, format] of [
    [`https://cdn.pitchapi.dev/images/players/${RICE}.webp`, `${COPY}${RICE}.webp`, "webp"],
    [`https://cdn.pitchapi.dev/images/teams/${ARSENAL}.webp`, `${COPY}${ARSENAL}.webp`, "webp"],
    [`https://cdn.pitchapi.dev/images/teams/${ARSENAL}.png`, `${COPY}${ARSENAL}.png`, "png"],
    [`https://cdn.pitchapi.dev/images/players/${RICE}.jpg`, `${COPY}${RICE}.jpg`, "jpeg"],
    [`https://cdn.pitchapi.dev/images/players/${RICE}.jpeg`, `${COPY}${RICE}.jpg`, "jpeg"],
  ]) {
    const { calls, fetcher } = recording(await image(format));
    const url = await fetchCardImageDataUrl(source, { fetcher });
    assert.match(url || "", /^data:image\/png;base64,[A-Za-z0-9+/]+=*$/, source);
    assert.deepEqual(calls, [{ url: copy, redirect: "error" }], source);
  }
});

test("C2 an image Vega packed itself is read from its copy", async () => {
  const hash = "ab".repeat(32);
  const { calls, fetcher } = recording(await image("png"));
  assert.ok(await fetchCardImageDataUrl(`https://media.vega.invalid/sha256/${hash}.png`, { fetcher }));
  assert.deepEqual(calls, [{ url: `${COPY}${hash}.png`, redirect: "error" }]);
});

test("C3 the copy's answer passes the same guards, and the provider is never asked instead", async () => {
  const source = `https://cdn.pitchapi.dev/images/players/${RICE}.webp`;
  const svg = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8"/></svg>');
  const webp = await raster("webp");
  for (const [name, respond] of [
    ["a missing copy (403)", () => new Response("<Error/>", { status: 403, headers: { "content-type": "application/xml" } })],
    ["a missing copy (404)", () => new Response("Not Found", { status: 404, headers: { "content-type": "text/plain" } })],
    ["an SVG sent as a WebP", () => new Response(svg, { headers: { "content-type": "image/webp" } })],
    ["a length over the cap", () => new Response(webp, { headers: { "content-type": "image/webp", "content-length": String(MAX_IMAGE_BYTES + 1) } })],
  ]) {
    const { calls, fetcher } = recording(respond);
    assert.equal(await fetchCardImageDataUrl(source, { fetcher }), null, name);
    assert.deepEqual(calls, [{ url: `${COPY}${RICE}.webp`, redirect: "error" }], `${name}: the copy alone is asked`);
  }
});

test("C4 nothing is fetched for an address outside the site's image gate", async () => {
  const { calls, fetcher } = recording(() => {
    throw new Error("nothing may be fetched");
  });
  for (const source of [
    `https://cdn.pitchapi.dev:8443/images/players/${RICE}.webp`,
    `https://user:pass@cdn.pitchapi.dev/images/players/${RICE}.webp`,
    `https://cdn.pitchapi.dev@evil.example/images/players/${RICE}.webp`,
    `http://cdn.pitchapi.dev/images/players/${RICE}.webp`,
    `https://cdn.pitchapi.dev.evil.example/images/players/${RICE}.webp`,
    `https://evil.example/images/players/${RICE}.webp`,
    `https://media.vega.invalid/sha256/${RICE}.gif`,
    `https://media.vega.invalid/other/${RICE}.png`,
    `${UEFA}?size=big`,
    "https://img.uefa.com/imgml/flags/70x70/50048.png",
    "https://upload.wikimedia.org/wikipedia/en/a/a1/Crest.png",
    "https://img.thesports.com/football/player/abc123.png",
    "https://169.254.169.254/latest/meta-data/",
    "data:image/png;base64,iVBORw0KGgo=",
    "file:///etc/passwd",
    "",
    null,
    undefined,
    42,
  ])
    assert.equal(await fetchCardImageDataUrl(source, { fetcher, env: { VEGA_API_EDGE_KEY: KEY } }), null, String(source));
  assert.deepEqual(calls, []);
});

test("C5 only a provider address's hash and extension reach the address read; Vega's own addresses are read as they are", async () => {
  const png = await image("png");
  // A dot segment in the provider's path: the address read is still built from the hash alone.
  let { calls, fetcher } = recording(png);
  assert.ok(await fetchCardImageDataUrl(`https://cdn.pitchapi.dev/images/x/../teams/${ARSENAL}.png`, { fetcher }));
  assert.deepEqual(calls, [{ url: `${COPY}${ARSENAL}.png`, redirect: "error" }]);
  const env = { NEXT_PUBLIC_SITE_URL: "https://site.example.test" };
  for (const address of [`${COPY}${ARSENAL}.png`, "https://site.example.test/branding/vega/share-1200x630.png"]) {
    ({ calls, fetcher } = recording(png));
    assert.ok(await fetchCardImageDataUrl(address, { fetcher, env }), address);
    assert.deepEqual(calls, [{ url: address, redirect: "error" }], address);
  }
});

test("C6 an address whose name gives no copy is asked of the API once, then that copy alone is read", async () => {
  const copy = `${COPY}${UEFA_COPY_HASH}.png`;
  // The address the pages ask for this crest (src/services/format.js safeImageUrl), on the API's origin.
  assert.equal(
    `${ASSETS}${encodeURIComponent(UEFA)}`,
    "https://dngp6kh9jx2bl.cloudfront.net/api/assets?url=https%3A%2F%2Fimg.uefa.com%2Fimgml%2FTP%2Fteams%2Flogos%2F70x70%2F50048.png",
  );
  for (const source of [
    UEFA,
    "https://upload.wikimedia.org/wikipedia/commons/a/a1/Crest.png",
    "https://img.thesports.com/football/team/abc123.png",
    "https://cdn.pitchapi.dev/images/teams/crest.webp",
    `https://cdn.pitchapi.dev/images/players/${RICE}.svg`,
    `https://cdn.pitchapi.dev/images/players/${RICE.toUpperCase()}.webp`,
    "https://cdn.pitchapi.dev/images/teams/a.png?w=64&url=https://evil.example/#frag",
  ]) {
    const { calls, seen, fetcher } = recording(await api(redirect(copy)));
    assert.match((await fetchCardImageDataUrl(source, { fetcher, env: { VEGA_API_EDGE_KEY: KEY } })) || "", /^data:image\/png;base64,/, source);
    const href = new URL(source).href;
    assert.deepEqual(calls, [{ url: `${ASSETS}${encodeURIComponent(href)}`, redirect: "manual" }, { url: copy, redirect: "error" }], source);
    const asked = new URL(calls[0].url);
    assert.equal(asked.origin + asked.pathname, `${API_ORIGIN}/api/assets`, source);
    assert.deepEqual([...asked.searchParams], [["url", href]], `${source}: the source is the one parameter's value`);
    // The key goes with the question to the API's route only: the copies are outside the per-address limit.
    assert.deepEqual(seen.map((s) => s.key), [KEY, null], `${source}: the API is asked with the site's key, the copy read without`);
    assert.ok(seen[0].signal && seen[0].signal === seen[1].signal, `${source}: one time budget for both reads`);
  }
  // Any redirect status the API may answer with, and a Location relative to the address asked (RFC 9110); no key
  // configured, no header.
  for (const [status, location] of [[301, copy], [302, copy], [303, copy], [307, copy], [308, copy], [307, new URL(copy).pathname]]) {
    const { calls, seen, fetcher } = recording(await api(redirect(location, status)));
    assert.ok(await fetchCardImageDataUrl(UEFA, { fetcher, env: {} }), `${status} ${location}`);
    assert.deepEqual(calls.at(-1), { url: copy, redirect: "error" }, `${status} ${location}`);
    assert.equal(calls.length, 2, `${status} ${location}`);
    assert.deepEqual(seen.map((s) => s.key), [null, null], `${status} ${location}: no key, no header`);
  }
});

test("C7 the API's answer is checked: anything but a redirect to a copy on the API's origin draws the initials", async () => {
  const copy = `${COPY}${UEFA_COPY_HASH}.png`;
  const png = await raster("png");
  for (const [name, answer] of [
    ["a source the API does not know (404)", () => new Response("Not Found", { status: 404, headers: { "content-type": "text/plain" } })],
    ["an image instead of a redirect (200)", () => new Response(png, { headers: { "content-type": "image/png" } })],
    ["a redirect without a Location", redirect(null)],
    ["a redirect to another host", redirect(`https://evil.example/data/sources/v2/images/${UEFA_COPY_HASH}.png`)],
    ["a redirect to the provider", redirect(UEFA)],
    ["a redirect to http", redirect(copy.replace("https:", "http:"))],
    ["a redirect with credentials", redirect(copy.replace("https://", "https://user:pass@"))],
    ["a redirect with a query", redirect(`${copy}?x=1`)],
    ["a redirect with a fragment", redirect(`${copy}#x`)],
    ["a protocol-relative redirect to another host", redirect(`//evil.example${new URL(copy).pathname}`)],
    ["a relative redirect out of the copies", redirect(`../read/home`)],
    ["a redirect to another path of the API", redirect(`${API_ORIGIN}/api/read/home`)],
    ["a redirect to an SVG", redirect(copy.replace(".png", ".svg"))],
    ["a redirect to a hidden segment", redirect(`${API_ORIGIN}/data/sources/.v2/${UEFA_COPY_HASH}.png`)],
    ["a redirect to another port", redirect(copy.replace(".net/", ".net:8443/"))],
  ]) {
    const { calls, fetcher } = recording((url) => (url.startsWith(ASSETS) ? answer() : new Response(png, { headers: { "content-type": "image/png" } })));
    assert.equal(await fetchCardImageDataUrl(UEFA, { fetcher }), null, name);
    assert.deepEqual(calls, [{ url: `${ASSETS}${encodeURIComponent(UEFA)}`, redirect: "manual" }], `${name}: nothing is read after it`);
  }
});
