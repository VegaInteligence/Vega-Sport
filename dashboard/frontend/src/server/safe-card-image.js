// Shared server-side image fetcher for /api/og and /api/rapport/image (OPT-1D).
// Enforces an explicit HTTPS origin allowlist and rejects redirects to prevent SSRF.
// Raster images only (no SVG, whatever the answer's type says), and a 2 MB cap held while
// reading: the announced length first, then the bytes counted, never a whole body buffered.
// A provider's portrait or crest is read from its copy on the API's origin, as the pages
// show it (resolved-media.js), never from the provider. When its name gives no copy (a UEFA
// club's crest), the API is asked where its copy is, and its answer is checked, not followed.
import { API_ORIGIN } from "../api-origin.js";
import { resolveSiteUrl } from "../brand-config.js";
import { acceptedImageSource } from "../services/image-source.js";
import {
  directMediaCopy,
  safeResolvedMedia,
} from "../services/resolved-media.js";
import { edgeKeyHeaders } from "./api-edge-key.js";

const IMAGE_TYPES = /^image\/(?:png|jpeg|webp|gif)$/;
const RASTER_FORMATS = new Set(["png", "jpeg", "webp", "gif"]);
const REDIRECTS = new Set([301, 302, 303, 307, 308]);
export const MAX_IMAGE_BYTES = 2_000_000;

function parseOrigin(raw) {
  if (typeof raw !== "string" || !raw.trim()) return "";
  try {
    const parsed = new URL(raw.trim());
    return parsed.protocol === "https:" ? parsed.origin : "";
  } catch {
    return "";
  }
}

export function allowedCardImageOrigins(env = process.env) {
  return new Set(
    [
      parseOrigin(API_ORIGIN),
      parseOrigin(env?.NEXT_PUBLIC_API_ORIGIN),
      parseOrigin(resolveSiteUrl(env)),
    ].filter(Boolean),
  );
}

export function isAllowedCardImageUrl(url, env = process.env) {
  if (typeof url !== "string" || !url.startsWith("https://")) return false;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (parsed.protocol !== "https:") return false;
  if (parsed.username || parsed.password) return false;
  if (parsed.pathname.includes("..") || url.includes("..")) return false;
  return allowedCardImageOrigins(env).has(parsed.origin);
}

/** The body's bytes, or null past `max`: refused on its announced length unread, else counted
 * while it is read and cancelled as soon as it goes past. */
async function readCapped(response, max) {
  const announced = response.headers.get("content-length");
  if (!response.body || (announced !== null && !(Number(announced) <= max))) {
    await response.body?.cancel().catch(() => {});
    return null;
  }
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return Buffer.concat(chunks, size);
    size += value.byteLength;
    if (size > max) {
      await reader.cancel().catch(() => {});
      return null;
    }
    chunks.push(value);
  }
}

/** The copy of a source the site accepts (image-source.js) whose name gives none, as the API
 * names it: GET /api/assets, the read the pages make, answers a redirect to it. That answer is
 * read, never followed: only a content-addressed copy on the API's origin is kept, else "". */
async function copyNamedByApi(source, { fetcher, signal, env }) {
  const asked = `${API_ORIGIN}/api/assets?url=${encodeURIComponent(new URL(source).href)}`;
  const response = await fetcher(asked, {
    signal,
    redirect: "manual",
    headers: edgeKeyHeaders(env),
  });
  await response.body?.cancel().catch(() => {});
  const location = response.headers.get("location");
  return REDIRECTS.has(response.status) && location
    ? safeResolvedMedia(new URL(location, asked).href)
    : "";
}

/** Fetches an allowlisted image and converts it to a bounded PNG data URL for Satori/next/og.
 * Most portraits and crests of the API's data are on the provider's CDN: such an image is read
 * from the API's copy of it, the same bytes named by their SHA-256 like the provider's file,
 * and only that hash and the extension reach the address read. An image whose name gives no
 * copy (a UEFA club's crest) is read from the copy the API names, within the same time. */
export async function fetchCardImageDataUrl(
  url,
  { maxSide = 320, timeoutMs = 3000, env = process.env, fetcher = fetch } = {},
) {
  let address = directMediaCopy(url) || url;
  const ask = !isAllowedCardImageUrl(address, env);
  if (ask && !acceptedImageSource(url)) return null;
  try {
    const signal = AbortSignal.timeout(timeoutMs);
    if (ask) address = await copyNamedByApi(url, { fetcher, signal, env });
    if (!isAllowedCardImageUrl(address, env)) return null;
    const response = await fetcher(address, { signal, redirect: "error" });
    const type = (response.headers.get("content-type") || "")
      .split(";")[0]
      .trim();
    if (!response.ok || !IMAGE_TYPES.test(type)) {
      await response.body?.cancel().catch(() => {});
      return null;
    }
    const bytes = await readCapped(response, MAX_IMAGE_BYTES);
    if (!bytes?.length) return null;
    const sharp = (await import("sharp")).default;
    const image = sharp(bytes);
    // What the bytes are, whatever the answer said: an SVG sent as a PNG is refused too.
    if (!RASTER_FORMATS.has((await image.metadata()).format)) return null;
    const png = await image
      .resize(maxSide, maxSide, { fit: "inside", withoutEnlargement: true })
      .png()
      .toBuffer();
    return `data:image/png;base64,${png.toString("base64")}`;
  } catch {
    return null;
  }
}
