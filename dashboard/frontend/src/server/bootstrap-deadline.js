/**
 * Hard wall-clock deadline for server-side SSR/ISR bootstraps.
 *
 * Next.js's patched `fetch(..., { next: { revalidate } })` strips `signal` during stale
 * Data Cache revalidation (`patch-fetch.js`) and can hold incremental-cache locks while waiting
 * on slow upstreams. Racing the entire bootstrap against an outer timer guarantees SSR/ISR
 * pages never hang past their latency budget.
 */
export async function runWithDeadline(work, timeoutMs, fallback = null) {
  if (!(Number.isFinite(timeoutMs) && timeoutMs > 0)) {
    return work(undefined);
  }
  const controller = new AbortController();
  let timer = null;
  const deadline = new Promise((resolve) => {
    timer = setTimeout(() => {
      try {
        controller.abort(new DOMException("Bootstrap deadline exceeded", "TimeoutError"));
      } catch {}
      resolve({ timedOut: true, value: fallback });
    }, timeoutMs);
    timer.unref?.();
  });
  const task = Promise.resolve()
    .then(() => work(controller.signal))
    .then((value) => ({ timedOut: false, value }))
    .catch((error) => {
      if (controller.signal.aborted) return { timedOut: true, value: fallback };
      throw error;
    });
  try {
    const outcome = await Promise.race([task, deadline]);
    return outcome.value;
  } finally {
    if (timer !== null) clearTimeout(timer);
  }
}
