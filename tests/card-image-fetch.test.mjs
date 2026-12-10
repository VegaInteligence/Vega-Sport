// The portraits and crests the report and Open Graph images draw (src/server/safe-card-image.js, used by
// /api/rapport/image and /api/og). Security port of 10 Dec 2026 (audit of 23 Nov 2026). Written before the change, when
// the fetcher took image/svg+xml and checked its 2 MB cap only once the whole body was in memory.
//
// Failure modes and expected outcomes (the network replaced by bodies whose reading is counted):
//  K1 An SVG (image/svg+xml), or one sent as image/png: no image; the first is not even read.
//  K2 A Content-Length over the 2 MB cap: no image, the body cancelled before it is read.
//  K3 No Content-Length, or a false one, and a body past the cap: no image, the reading stopped just past the cap
//     instead of going to the end.
//  K4 A PNG, JPEG, WebP or GIF within the cap: a PNG data URL, as before; an announced length of exactly the cap is
//     not refused.
//  K5 As before: an answer that is not 200 or not an image, an empty body, a host outside the allowlist (never
//     fetched), and no redirect followed.
import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { fetchCardImageDataUrl } from "../dashboard/frontend/src/server/safe-card-image.js";

const sharp = createRequire(new URL("../dashboard/package.json", import.meta.url))("sharp");
const URL_OK = "https://dngp6kh9jx2bl.cloudfront.net/data/sources/a-0123456789abcdef01234567.webp";
const CAP = 2_000_000;
const CHUNK = 65_536;
const SVG = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8"><rect width="8" height="8" fill="#c00"/></svg>');
const raster = (format) => sharp({ create: { width: 8, height: 8, channels: 3, background: "#0a0" } })[format]().toBuffer();

/** A body of `total` bytes served in chunks; `seen.pulled` counts what was taken from it, `seen.cancelled` its end. */
function counted(total, prefix = Buffer.alloc(0)) {
  const seen = { pulled: 0, cancelled: false };
  const body = new ReadableStream({
    pull(controller) {
      if (seen.pulled >= total) return controller.close();
      const size = Math.min(CHUNK, total - seen.pulled);
      const chunk = new Uint8Array(size);
      if (seen.pulled === 0) chunk.set(prefix.subarray(0, size));
      seen.pulled += size;
      controller.enqueue(chunk);
    },
    cancel() {
      seen.cancelled = true;
    },
  });
  return { body, seen };
}
const answer = (body, headers, status = 200) => async () => new Response(body, { status, headers });

test("K1 an SVG is refused, whatever its type says", async () => {
  const declared = counted(SVG.length, SVG);
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(declared.body, { "content-type": "image/svg+xml" }) }), null);
  assert.ok(declared.seen.pulled <= CHUNK && declared.seen.cancelled, "an SVG answer is not read");
  // Sent as a PNG: the bytes say what it is.
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(SVG, { "content-type": "image/png" }) }), null);
});

test("K2 a Content-Length over the cap: the body is cancelled, not read", async () => {
  const big = counted(3 * CAP);
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(big.body, { "content-type": "image/png", "content-length": String(3 * CAP) }) }), null);
  assert.ok(big.seen.cancelled, "the body is cancelled");
  assert.ok(big.seen.pulled <= 2 * CHUNK, `read ${big.seen.pulled} bytes`);
  const malformed = counted(CHUNK);
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(malformed.body, { "content-type": "image/png", "content-length": "lots" }) }), null);
});

test("K3 without a Content-Length, or with a false one, the reading stops past the cap", async () => {
  for (const headers of [{ "content-type": "image/png" }, { "content-type": "image/png", "content-length": "1000" }]) {
    const endless = counted(8 * CAP);
    assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(endless.body, headers) }), null);
    assert.ok(endless.seen.pulled <= CAP + 2 * CHUNK, `read ${endless.seen.pulled} bytes of ${8 * CAP} (${JSON.stringify(headers)})`);
    assert.ok(endless.seen.cancelled, "the rest is cancelled");
  }
});

test("K4 a raster image within the cap becomes a PNG data URL, as before", async () => {
  for (const [format, type] of [["png", "image/png"], ["jpeg", "image/jpeg"], ["webp", "image/webp"], ["gif", "image/gif"]]) {
    const bytes = await raster(format);
    const url = await fetchCardImageDataUrl(URL_OK, { fetcher: answer(bytes, { "content-type": `${type}; charset=binary` }) });
    assert.match(url || "", /^data:image\/png;base64,[A-Za-z0-9+/]+=*$/, format);
    const png = Buffer.from(url.split(",")[1], "base64");
    assert.equal((await sharp(png).metadata()).format, "png");
  }
  // An announced length of exactly the cap is within it.
  const png = await raster("png");
  assert.ok(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(png, { "content-type": "image/png", "content-length": String(CAP) }) }));
});

test("K5 unchanged: refused answers, hosts and redirects", async () => {
  const png = await raster("png");
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(png, { "content-type": "image/png" }, 404) }), null);
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(png, { "content-type": "text/html" }) }), null);
  assert.equal(await fetchCardImageDataUrl(URL_OK, { fetcher: answer(new Uint8Array(0), { "content-type": "image/png" }) }), null);
  let fetched = 0, redirect;
  const fetcher = async (url, options) => {
    fetched++;
    redirect = options?.redirect;
    return new Response(png, { headers: { "content-type": "image/png" } });
  };
  for (const url of ["https://evil.example/a.png", "http://dngp6kh9jx2bl.cloudfront.net/a.png", "https://user@dngp6kh9jx2bl.cloudfront.net/a.png", null])
    assert.equal(await fetchCardImageDataUrl(url, { fetcher }), null, String(url));
  assert.equal(fetched, 0);
  assert.ok(await fetchCardImageDataUrl(URL_OK, { fetcher }));
  assert.equal(redirect, "error");
});
