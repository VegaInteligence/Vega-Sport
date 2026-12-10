// The portraits and crests of the report and Open Graph cards (src/server/safe-card-image.js, used by /api/rapport/image
// and /api/og). Written before the change: since 6 Dec 2026 (OPT-1D) the fetcher reads only Vega's own origins, and most
// portraits and crests of the API's data are on the provider's CDN (cdn.pitchapi.dev), so the cards drew initials. On
// 10 Dec every one of 1,102 provider images of the published seasons had a copy on the API's origin, the same bytes,
// at the address its file name gives (the file is named by the SHA-256 of its bytes): the pages already show that copy
// (src/services/resolved-media.js). The cards now read it too, and never the provider.
//
// Failure modes and expected outcomes (the network replaced by a fetcher that records what it is asked):
//  C1 A provider's portrait or crest (players, teams; WebP, PNG, JPEG): one read, of its copy on the API's origin
//     (data/sources/v2/images/<hash>.<ext>), redirects refused; the card gets a PNG data URL.
//  C2 A reference to an image Vega packed itself (media.vega.invalid/sha256/<hash>.<ext>): read from its copy the same way.
//  C3 The copy's answer passes the same guards: a missing copy (403 or 404), an SVG sent as a WebP, a length over the
//     cap give no image (the card draws the initials), and the provider is never asked instead.
//  C4 No other host: a provider address that names no copy (other path or file name, query, fragment, port, credentials,
//     http), a look-alike host, another provider (UEFA, Wikimedia, TheSports), anything else: no image, nothing fetched.
//  C5 Only the hash and the extension of a provider's address reach the address read; an address already on the API's
//     or the site's origin is read as it is.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { API_ORIGIN } from "../dashboard/frontend/src/api-origin.js";
import { MAX_IMAGE_BYTES, fetchCardImageDataUrl } from "../dashboard/frontend/src/server/safe-card-image.js";

const sharp = createRequire(new URL("../dashboard/package.json", import.meta.url))("sharp");
// Real file names of the API's data (10 Dec 2026): D. Rice's portrait and Arsenal's crest.
const RICE = "842a90e25d9c6e84c7fd8268f7e9ae0769b95f18bc9b79269542a50eb8d4ecb5";
const ARSENAL = "cc89aa6a111b43694223ca0506940e05f825369c259a6c8bf4ab8cf8b080a05b";
const COPY = `${API_ORIGIN}/data/sources/v2/images/`;
const TYPE = { webp: "image/webp", png: "image/png", jpeg: "image/jpeg" };
const raster = (format) => sharp({ create: { width: 8, height: 8, channels: 3, background: "#c00" } })[format]().toBuffer();

/** A fetcher answering `respond(url)`; `calls` lists what it was asked (address and redirect mode). */
function recording(respond) {
  const calls = [];
  const fetcher = async (url, options) => {
    calls.push({ url: String(url), redirect: options?.redirect });
    return respond(String(url));
  };
  return { calls, fetcher };
}
const image = async (format) => {
  const bytes = await raster(format);
  return () => new Response(bytes, { headers: { "content-type": TYPE[format] } });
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

test("C4 no other host: an address that names no copy, or of any other host, is never fetched", async () => {
  const { calls, fetcher } = recording(() => {
    throw new Error("nothing may be fetched");
  });
  for (const source of [
    "https://cdn.pitchapi.dev/images/players/portrait.webp",
    `https://cdn.pitchapi.dev/images/players/${RICE.slice(1)}.webp`,
    `https://cdn.pitchapi.dev/images/players/${RICE.toUpperCase()}.webp`,
    `https://cdn.pitchapi.dev/images/players/${RICE}.svg`,
    `https://cdn.pitchapi.dev/images/players/${RICE}.gif`,
    `https://cdn.pitchapi.dev/players/${RICE}.webp`,
    `https://cdn.pitchapi.dev/images/players/${RICE}.webp?w=64`,
    `https://cdn.pitchapi.dev/images/players/${RICE}.webp#x`,
    `https://cdn.pitchapi.dev:8443/images/players/${RICE}.webp`,
    `https://user:pass@cdn.pitchapi.dev/images/players/${RICE}.webp`,
    `https://cdn.pitchapi.dev@evil.example/images/players/${RICE}.webp`,
    `http://cdn.pitchapi.dev/images/players/${RICE}.webp`,
    `https://cdn.pitchapi.dev.evil.example/images/players/${RICE}.webp`,
    `https://evil.example/images/players/${RICE}.webp`,
    `https://media.vega.invalid/sha256/${RICE}.gif`,
    `https://media.vega.invalid/other/${RICE}.png`,
    "https://img.uefa.com/imgml/TP/teams/logos/70x70/50048.png",
    "https://upload.wikimedia.org/wikipedia/commons/a/a1/Crest.png",
    "https://img.thesports.com/football/team/abc123.png",
    "https://169.254.169.254/latest/meta-data/",
    "data:image/png;base64,iVBORw0KGgo=",
    "file:///etc/passwd",
    "",
    null,
    undefined,
    42,
  ])
    assert.equal(await fetchCardImageDataUrl(source, { fetcher }), null, String(source));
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
