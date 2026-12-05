// Shared server-side image fetcher for /api/og and /api/rapport/image (OPT-1D).
// Enforces an explicit HTTPS origin allowlist and rejects redirects to prevent SSRF.
import { API_ORIGIN } from "../api-origin.js";
import { resolveSiteUrl } from "../brand-config.js";

const IMAGE_TYPES = /^image\/(?:png|jpeg|webp|gif|svg\+xml)$/;
const MAX_IMAGE_BYTES = 2_000_000;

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

/** Fetches an allowlisted image and converts it to a bounded PNG data URL for Satori/next/og. */
export async function fetchCardImageDataUrl(
  url,
  { maxSide = 320, timeoutMs = 3000, env = process.env, fetcher = fetch } = {},
) {
  if (!isAllowedCardImageUrl(url, env)) return null;
  try {
    const response = await fetcher(url, {
      signal: AbortSignal.timeout(timeoutMs),
      redirect: "error",
    });
    const type = (response.headers.get("content-type") || "").split(";")[0].trim();
    if (!response.ok || !IMAGE_TYPES.test(type)) return null;
    const bytes = Buffer.from(await response.arrayBuffer());
    if (bytes.length === 0 || bytes.length > MAX_IMAGE_BYTES) return null;
    const sharp = (await import("sharp")).default;
    const png = await sharp(bytes)
      .resize(maxSide, maxSide, { fit: "inside", withoutEnlargement: true })
      .png()
      .toBuffer();
    return `data:image/png;base64,${png.toString("base64")}`;
  } catch {
    return null;
  }
}
