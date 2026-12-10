/** Thin bridge so resources.js does not statically import navigation-acceptance.js. */
let onCacheRead = null;

export function registerAcceptanceCacheRead(fn) {
  onCacheRead = typeof fn === "function" ? fn : null;
}

export function recordAcceptanceCacheRead(kind) {
  onCacheRead?.(kind);
}
