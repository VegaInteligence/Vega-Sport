// Lightweight first-party Core Web Vitals ingestion endpoint (OPT-5F).
// Same security discipline as /api/csp-report: POST-only, strict content-type and byte ceiling,
// allowlisted metrics, stripped query strings (zero PII), fixed-window log quota, 204 response.
export const dynamic = "force-dynamic";

export const MAX_BYTES = 2 * 1024;
export const LOG_QUOTA = 30;
const WINDOW_MS = 60 * 1000;
const TYPES = ["application/json", "text/plain"];
const MAX_PATH_LEN = 120;

const METRIC_BOUNDS = Object.freeze({
  LCP: { max: 60_000, decimals: 0 },
  INP: { max: 60_000, decimals: 0 },
  FCP: { max: 60_000, decimals: 0 },
  TTFB: { max: 60_000, decimals: 0 },
  CLS: { max: 20, decimals: 3 },
});

let windowStart = 0;
let logged = 0;
let dropped = 0;

export function __resetForTests() {
  windowStart = 0;
  logged = 0;
  dropped = 0;
}

const empty = (status) =>
  new Response(null, { status, headers: { "Cache-Control": "no-store" } });

async function readBounded(request) {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > MAX_BYTES) return null;
  const reader = request.body?.getReader();
  if (!reader) return "";
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BYTES) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  return new TextDecoder().decode(Buffer.concat(chunks));
}

function normalizePath(raw) {
  if (typeof raw !== "string" || !raw) return "/";
  const clean = raw.split(/[?#]/, 1)[0] || "/";
  const prefixed = clean.startsWith("/") ? clean : `/${clean}`;
  return prefixed.slice(0, MAX_PATH_LEN);
}

function sanitizeMetrics(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const out = {};
  for (const [name, spec] of Object.entries(METRIC_BOUNDS)) {
    const v = Number(raw[name]);
    if (!Number.isFinite(v) || v < 0 || v > spec.max) continue;
    const scale = 10 ** spec.decimals;
    out[name] = Math.round(v * scale) / scale;
  }
  return Object.keys(out).length ? out : null;
}

function logLine(payload) {
  const now = Date.now();
  if (now - windowStart >= WINDOW_MS) {
    if (dropped) console.info("[vitals] " + JSON.stringify({ dropped }));
    windowStart = now;
    logged = 0;
    dropped = 0;
  }
  if (logged < LOG_QUOTA) {
    logged++;
    console.info("[vitals] " + JSON.stringify(payload));
  } else {
    dropped++;
  }
}

export async function POST(request) {
  const type = (request.headers.get("content-type") || "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (!TYPES.includes(type)) return empty(415);
  const body = await readBounded(request);
  if (body === null) return empty(413);
  let parsed;
  try {
    parsed = JSON.parse(body);
  } catch {
    return empty(400);
  }
  const metrics = sanitizeMetrics(parsed?.metrics);
  if (metrics) {
    logLine({ path: normalizePath(parsed?.path), metrics });
  }
  return empty(204);
}
