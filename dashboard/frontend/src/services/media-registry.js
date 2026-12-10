import { acceptedImageSource } from "./image-source.js";
import { safeResolvedMedia } from "./resolved-media.js";
let enabled = false;
let snapshot = Object.freeze(Object.create(null));
const listeners = new Set();
const urlListeners = new Map();
const limit = 2048;
const sourceAllowed = acceptedImageSource;
export function mediaRepresentationEnabled() {
  return typeof window !== "undefined" && enabled;
}
export function getResolvedSnapshot() {
  return typeof window === "undefined" ? null : snapshot;
}
export function resolveRegisteredMedia(
  source,
  initial,
  current = getResolvedSnapshot(),
) {
  return source && current && Object.hasOwn(current, source)
    ? current[source] || ""
    : initial;
}
export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
export const subscribeMedia = subscribe;
/** Per-URL listener subscription so updating one media alias only re-renders matching <Media> nodes. */
export function subscribeMediaUrl(url, listener) {
  if (!url) return () => {};
  let bucket = urlListeners.get(url);
  if (!bucket) {
    bucket = new Set();
    urlListeners.set(url, bucket);
  }
  bucket.add(listener);
  return () => {
    bucket.delete(listener);
    if (bucket.size === 0) urlListeners.delete(url);
  };
}
/** Only public verified mappings are retained, never data from an SSR request. */
export function acceptMediaPayload(path, body) {
  if (typeof window === "undefined" || !body || typeof body !== "object")
    return;
  let pathname;
  try {
    pathname = new URL(path, "https://statarena.invalid").pathname;
  } catch {
    return;
  }
  if (pathname === "/api/dashboard/manifest")
    enabled = body.capabilities?.resolvedMedia === true;
  const media = body.media;
  if (!media || typeof media !== "object" || Array.isArray(media)) return;
  const map = new Map(Object.entries(snapshot));
  const changedUrls = new Set();
  // An explicit fresh representation may remove an alias; only walk body.data when tracked
  // aliases exist in the registry so empty/cold snapshots never incur full-tree DFS.
  if (map.size > 0 && body.data) {
    const visit = (value) => {
      if (!value || typeof value !== "object") return;
      if (Array.isArray(value)) {
        for (const item of value) visit(item);
        return;
      }
      for (const [key, item] of Object.entries(value)) {
        if (
          (key === "imageUrl" || key === "image_url") &&
          typeof item === "string" &&
          !Object.hasOwn(media, item) &&
          sourceAllowed(item) &&
          map.get(item) !== null
        ) {
          map.delete(item);
          map.set(item, null);
          changedUrls.add(item);
        } else if (item && typeof item === "object") visit(item);
      }
    };
    visit(body.data);
  }
  for (const [source, value] of Object.entries(media)) {
    const target = safeResolvedMedia(value);
    if (!sourceAllowed(source)) continue;
    if (!target) {
      if (map.get(source) !== null) {
        map.delete(source);
        map.set(source, null);
        changedUrls.add(source);
      }
      continue;
    }
    if (map.get(source) === target) continue;
    map.delete(source);
    map.set(source, target);
    changedUrls.add(source);
  }
  if (changedUrls.size === 0) return;
  while (map.size > limit) {
    const evicted = map.keys().next().value;
    map.delete(evicted);
    changedUrls.add(evicted);
  }
  snapshot = Object.freeze(Object.fromEntries(map));
  for (const listener of listeners) listener();
  if (urlListeners.size > 0) {
    for (const url of changedUrls) {
      const bucket = urlListeners.get(url);
      if (!bucket) continue;
      for (const listener of bucket) listener();
    }
  }
}
