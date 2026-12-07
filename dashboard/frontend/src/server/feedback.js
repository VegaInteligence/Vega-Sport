/**
 * Server-side handler for user feedback submissions (`POST /api/feedback`).
 * Validates same-origin CSRF headers, payload shape, honeypot, and in-instance rate limits,
 * then delivers one email to every configured team recipient via the Resend REST API.
 *
 * Environment variables (server-only, never NEXT_PUBLIC_):
 *   - RESEND_API_KEY: provisioned via the Vercel Resend integration
 *   - FEEDBACK_TO_EMAILS: comma-separated recipient email addresses
 *   - FEEDBACK_FROM_EMAIL: optional verified sender (defaults to Resend's onboarding sender)
 */

import { resolveSiteUrl } from "../brand-config.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../i18n/config.js";

export const RESEND_ENDPOINT = "https://api.resend.com/emails";
export const DEFAULT_FROM_EMAIL = "Vega Sport <onboarding@resend.dev>";
export const MAX_BODY = 16 * 1024;
export const MIN_MESSAGE_LENGTH = 3;
export const MAX_MESSAGE_LENGTH = 4000;
export const MAX_PAGE_LENGTH = 500;
export const MAX_ENTITY_NAME_LENGTH = 160;
export const MAX_ENTITY_ID_LENGTH = 64;
export const RATE_WINDOW_MS = 10 * 60 * 1000;
export const RATE_MAX_PER_IP = 5;
export const RATE_MAX_GLOBAL = 30;
const MAX_TRACKED_IPS = 1000;

const JSON_TYPE = /^application\/json\s*(;.*)?$/i;
const SIMPLE_EMAIL = /^[^\s@<>",;]+@[^\s@<>",;]+\.[^\s@<>",;]+$/;
const DISPLAY_EMAIL = /^[^<>\r\n]+<([^\s@<>",;]+@[^\s@<>",;]+\.[^\s@<>",;]+)>$/;

export const VALID_MOODS = Object.freeze(["sad", "neutral", "happy"]);
export const VALID_ENTITY_TYPES = Object.freeze([
  "overview",
  "competition",
  "player",
  "club",
  "fantasy",
]);

const MOOD_SET = new Set(VALID_MOODS);
const ENTITY_TYPE_SET = new Set(VALID_ENTITY_TYPES);

const MOOD_META = Object.freeze({
  sad: Object.freeze({ emoji: "😞", label: "Negative" }),
  neutral: Object.freeze({ emoji: "😐", label: "Neutral" }),
  happy: Object.freeze({ emoji: "😊", label: "Positive" }),
});

const ENTITY_LABELS = Object.freeze({
  overview: "Overview",
  competition: "Competition",
  player: "Player",
  club: "Club",
  fantasy: "Fantasy",
});

const CODES = {
  METHOD_NOT_ALLOWED: [405, false, "Method not allowed."],
  INVALID_REQUEST: [400, false, "Invalid request."],
  ORIGIN_REFUSED: [403, false, "Origin not allowed."],
  UNSUPPORTED_MEDIA_TYPE: [415, false, "JSON body expected."],
  BODY_TOO_LARGE: [413, false, "Feedback payload is too large."],
  INVALID_PAYLOAD: [400, false, "Please describe what looks wrong."],
  RATE_LIMITED: [429, true, "Too many submissions. Please try again later."],
  FEEDBACK_UNAVAILABLE: [
    503,
    false,
    "Feedback delivery is not configured yet.",
  ],
  FEEDBACK_SEND_FAILED: [
    502,
    true,
    "Could not send feedback right now. Please try again.",
  ],
};

const BASE_HEADERS = {
  "content-type": "application/json; charset=utf-8",
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
};

const ipWindows = new Map();
let globalWindow = { start: 0, count: 0 };

export function __resetFeedbackRateLimitForTests() {
  ipWindows.clear();
  globalWindow = { start: 0, count: 0 };
}

function failure(code, headers = {}, message) {
  const [status, retry, fallback] = CODES[code];
  return new Response(
    JSON.stringify({
      ok: false,
      error: { code, message: message ?? fallback, retry },
    }),
    { status, headers: { ...BASE_HEADERS, ...headers } },
  );
}

function ownOrigin(request, url) {
  const host = (
    request.headers.get("x-forwarded-host") ??
    request.headers.get("host") ??
    ""
  )
    .split(",")[0]
    .trim();
  if (!host) return url.origin;
  const proto = (
    request.headers.get("x-forwarded-proto") ?? url.protocol.replace(/:$/, "")
  )
    .split(",")[0]
    .trim();
  try {
    return new URL(`${proto}://${host}`).origin;
  } catch {
    return url.origin;
  }
}

export function parseRecipients(raw) {
  if (typeof raw !== "string" || !raw.trim()) return [];
  const seen = new Set();
  const out = [];
  for (const part of raw.split(/[,;]/)) {
    const addr = part.trim();
    if (!addr || /[\r\n]/.test(addr) || !SIMPLE_EMAIL.test(addr)) continue;
    const key = addr.toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    out.push(addr);
  }
  return out;
}

export function resolveFromEmail(raw) {
  if (typeof raw !== "string") return DEFAULT_FROM_EMAIL;
  const value = raw.trim();
  if (!value || /[\r\n]/.test(value)) return DEFAULT_FROM_EMAIL;
  if (SIMPLE_EMAIL.test(value) || DISPLAY_EMAIL.test(value)) return value;
  return DEFAULT_FROM_EMAIL;
}

function sanitizeSingleLine(value, maxLen) {
  if (typeof value !== "string") return "";
  return value
    .replace(/[\r\n\t]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, maxLen);
}

export function sanitizePagePath(value) {
  if (typeof value !== "string") return "/";
  const cleaned = value.replace(/[\r\n\t]+/g, "").trim();
  if (!cleaned || !cleaned.startsWith("/") || cleaned.startsWith("//")) {
    return "/";
  }
  return cleaned.slice(0, MAX_PAGE_LENGTH);
}

function escapeHtml(text) {
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function clientIp(request) {
  const forwarded = request.headers.get("x-forwarded-for");
  if (forwarded) {
    const first = forwarded.split(",")[0].trim();
    if (first) return first.slice(0, 64);
  }
  const realIp = request.headers.get("x-real-ip")?.trim();
  return realIp ? realIp.slice(0, 64) : "unknown";
}

function consumeRateLimit(ip, now) {
  if (now - globalWindow.start >= RATE_WINDOW_MS) {
    globalWindow = { start: now, count: 0 };
  }
  if (globalWindow.count >= RATE_MAX_GLOBAL) {
    const retryAfter = Math.max(
      1,
      Math.ceil((globalWindow.start + RATE_WINDOW_MS - now) / 1000),
    );
    return { allowed: false, retryAfter };
  }

  let bucket = ipWindows.get(ip);
  if (!bucket || now - bucket.start >= RATE_WINDOW_MS) {
    if (ipWindows.size >= MAX_TRACKED_IPS) {
      for (const [key, entry] of ipWindows) {
        if (now - entry.start >= RATE_WINDOW_MS) ipWindows.delete(key);
      }
      if (ipWindows.size >= MAX_TRACKED_IPS) {
        const oldest = ipWindows.keys().next().value;
        if (oldest !== undefined) ipWindows.delete(oldest);
      }
    }
    bucket = { start: now, count: 0 };
    ipWindows.set(ip, bucket);
  }

  if (bucket.count >= RATE_MAX_PER_IP) {
    const retryAfter = Math.max(
      1,
      Math.ceil((bucket.start + RATE_WINDOW_MS - now) / 1000),
    );
    return { allowed: false, retryAfter };
  }

  bucket.count += 1;
  globalWindow.count += 1;
  return { allowed: true, retryAfter: 0 };
}

async function readBounded(request) {
  const declared = Number(request.headers.get("content-length"));
  if (Number.isFinite(declared) && declared > MAX_BODY) return null;
  const reader = request.body?.getReader();
  if (!reader) return "";
  const chunks = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > MAX_BODY) {
      await reader.cancel();
      return null;
    }
    chunks.push(value);
  }
  return new TextDecoder().decode(Buffer.concat(chunks));
}

export function decideFeedbackRequest(request) {
  if (request.method !== "POST") {
    return { refuse: failure("METHOD_NOT_ALLOWED", { allow: "POST" }) };
  }
  const url = new URL(request.url);
  if (url.search) return { refuse: failure("INVALID_REQUEST") };

  const headers = request.headers;
  const site = headers.get("sec-fetch-site");
  const origin = headers.get("origin");
  const own = ownOrigin(request, url);
  const sameOrigin =
    site !== null
      ? site === "same-origin" && (origin === null || origin === own)
      : origin === own;
  if (!sameOrigin) return { refuse: failure("ORIGIN_REFUSED") };
  if (!JSON_TYPE.test(headers.get("content-type") ?? "")) {
    return { refuse: failure("UNSUPPORTED_MEDIA_TYPE") };
  }
  return { ok: true };
}

export function validateFeedbackPayload(parsed) {
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { error: "Payload must be a JSON object." };
  }
  if (typeof parsed.website === "string" && parsed.website.trim().length > 0) {
    return { honeypot: true };
  }
  if (typeof parsed.message !== "string") {
    return { error: "Message is required." };
  }
  const message = parsed.message.replace(/\r\n?/g, "\n").trim();
  if (
    message.length < MIN_MESSAGE_LENGTH ||
    message.length > MAX_MESSAGE_LENGTH
  ) {
    return { error: "Message length out of range." };
  }

  let mood = null;
  if (parsed.mood !== undefined && parsed.mood !== null && parsed.mood !== "") {
    if (typeof parsed.mood !== "string" || !MOOD_SET.has(parsed.mood)) {
      return { error: "Invalid mood." };
    }
    mood = parsed.mood;
  }

  let entityType = "";
  if (
    parsed.entityType !== undefined &&
    parsed.entityType !== null &&
    parsed.entityType !== ""
  ) {
    if (
      typeof parsed.entityType !== "string" ||
      !ENTITY_TYPE_SET.has(parsed.entityType)
    ) {
      return { error: "Invalid entity type." };
    }
    entityType = parsed.entityType;
  }

  const page = sanitizePagePath(parsed.page);
  const entityName = sanitizeSingleLine(
    parsed.entityName,
    MAX_ENTITY_NAME_LENGTH,
  );
  const entityId = sanitizeSingleLine(parsed.entityId, MAX_ENTITY_ID_LENGTH);
  const lang = normalizeLanguage(parsed.lang) || DEFAULT_LANGUAGE;

  return {
    data: {
      message,
      mood,
      page,
      entityType,
      entityName,
      entityId,
      lang,
    },
  };
}

export function buildFeedbackEmail({
  message,
  mood,
  page,
  entityType,
  entityName,
  entityId,
  lang,
  siteUrl = resolveSiteUrl(),
  submittedAt = new Date().toISOString(),
}) {
  const moodInfo = mood ? MOOD_META[mood] : null;
  const sectionLabel = ENTITY_LABELS[entityType] || "Page";
  const baseOrigin = siteUrl.replace(/\/+$/, "");
  const fullUrl = `${baseOrigin}${page}`;

  const subjectContext = entityName
    ? `${sectionLabel}: ${entityName}`
    : entityType
      ? `${sectionLabel} (${page})`
      : page;
  const subject = sanitizeSingleLine(
    `[Vega Sport Feedback] ${moodInfo ? `${moodInfo.emoji} ` : ""}${subjectContext}`,
    140,
  );

  const entityDetail = entityName
    ? entityId
      ? `${entityName} (${entityId})`
      : entityName
    : entityId || "—";
  const sentimentText = moodInfo
    ? `${moodInfo.emoji} ${moodInfo.label}`
    : "Not selected";

  const text = [
    "Vega Sport — User feedback",
    "",
    `Page: ${fullUrl}`,
    `Section: ${sectionLabel}`,
    `Entity: ${entityDetail}`,
    `Sentiment: ${sentimentText}`,
    `Language: ${lang}`,
    `Submitted: ${submittedAt}`,
    "",
    "Message:",
    message,
  ].join("\n");

  const html = `<!doctype html>
<html lang="en">
<body style="margin:0;padding:24px;background:#f6f8fb;color:#0d2134;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:14px;line-height:1.5;">
  <div style="max-width:600px;margin:0 auto;background:#ffffff;border:1px solid #e2e7ee;border-radius:12px;padding:24px;">
    <h1 style="margin:0 0 16px;font-size:18px;line-height:1.3;color:#081726;">Vega Sport — User feedback</h1>
    <table style="width:100%;border-collapse:collapse;margin-bottom:18px;font-size:13px;">
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Page</td>
        <td style="padding:6px 0;word-break:break-all;"><a href="${escapeHtml(fullUrl)}" style="color:#155db7;text-decoration:none;">${escapeHtml(fullUrl)}</a></td>
      </tr>
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Section</td>
        <td style="padding:6px 0;">${escapeHtml(sectionLabel)}</td>
      </tr>
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Entity</td>
        <td style="padding:6px 0;">${escapeHtml(entityDetail)}</td>
      </tr>
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Sentiment</td>
        <td style="padding:6px 0;">${escapeHtml(sentimentText)}</td>
      </tr>
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Language</td>
        <td style="padding:6px 0;">${escapeHtml(lang)}</td>
      </tr>
      <tr>
        <td style="padding:6px 12px 6px 0;color:#55677b;white-space:nowrap;vertical-align:top;">Submitted</td>
        <td style="padding:6px 0;">${escapeHtml(submittedAt)}</td>
      </tr>
    </table>
    <div style="padding:14px 16px;background:#f6f8fb;border:1px solid #e2e7ee;border-radius:8px;white-space:pre-wrap;word-break:break-word;color:#081726;">${escapeHtml(message)}</div>
  </div>
</body>
</html>`;

  return { subject, text, html };
}

export async function handleFeedbackRequest(
  request,
  {
    env = process.env,
    fetch: fetchImpl = globalThis.fetch,
    timeoutMs = 8000,
    now = () => Date.now(),
    recordMetric = () => {},
  } = {},
) {
  const decision = decideFeedbackRequest(request);
  if (decision.refuse) return decision.refuse;

  const rawBody = await readBounded(request);
  if (rawBody === null) return failure("BODY_TOO_LARGE");

  let parsed;
  try {
    parsed = JSON.parse(rawBody);
  } catch {
    return failure("INVALID_REQUEST");
  }

  const validated = validateFeedbackPayload(parsed);
  if (validated.honeypot) {
    recordMetric("feedback.submitted", 1, {
      outcome: "honeypot",
      entity_type: "unknown",
    });
    return new Response(JSON.stringify({ ok: true }), {
      status: 200,
      headers: BASE_HEADERS,
    });
  }
  if (validated.error) {
    return failure("INVALID_PAYLOAD");
  }

  const { data } = validated;
  const entityTag = data.entityType || "other";

  const rate = consumeRateLimit(clientIp(request), now());
  if (!rate.allowed) {
    recordMetric("feedback.submitted", 1, {
      outcome: "rate_limited",
      entity_type: entityTag,
    });
    return failure("RATE_LIMITED", { "retry-after": String(rate.retryAfter) });
  }

  const apiKey = (env.RESEND_API_KEY || "").trim();
  const recipients = parseRecipients(env.FEEDBACK_TO_EMAILS || "");
  if (!apiKey || recipients.length === 0) {
    console.warn(
      "[feedback] delivery unavailable: missing RESEND_API_KEY or FEEDBACK_TO_EMAILS",
    );
    recordMetric("feedback.submitted", 1, {
      outcome: "unconfigured",
      entity_type: entityTag,
    });
    return failure("FEEDBACK_UNAVAILABLE");
  }

  const from = resolveFromEmail(env.FEEDBACK_FROM_EMAIL || "");
  const email = buildFeedbackEmail({
    ...data,
    siteUrl: resolveSiteUrl(env),
    submittedAt: new Date(now()).toISOString(),
  });

  const startedAt = performance.now();
  const controller = new AbortController();
  const timer = setTimeout(
    () => controller.abort(new Error("timeout")),
    timeoutMs,
  );
  let response;
  let responseText = "";
  try {
    response = await fetchImpl(RESEND_ENDPOINT, {
      method: "POST",
      headers: {
        authorization: `Bearer ${apiKey}`,
        "content-type": "application/json",
        accept: "application/json",
      },
      body: JSON.stringify({
        from,
        to: recipients,
        subject: email.subject,
        text: email.text,
        html: email.html,
      }),
      cache: "no-store",
      redirect: "error",
      signal: controller.signal,
    });
    responseText = await response.text();
  } catch (error) {
    const durationMs = Math.round(performance.now() - startedAt);
    console.error("[feedback] resend request failed", {
      name: error?.name || "Error",
    });
    recordMetric("feedback.submitted", 1, {
      outcome: "network_error",
      entity_type: entityTag,
    });
    recordMetric("feedback.email_duration_ms", durationMs, {
      outcome: "network_error",
    });
    return failure("FEEDBACK_SEND_FAILED");
  } finally {
    clearTimeout(timer);
  }

  const durationMs = Math.round(performance.now() - startedAt);
  let resendBody = null;
  try {
    resendBody = responseText ? JSON.parse(responseText) : null;
  } catch {}

  if (!response.ok) {
    console.error("[feedback] resend rejected email", {
      status: response.status,
      errorName: resendBody?.name || "unknown",
      errorMessage:
        typeof resendBody?.message === "string"
          ? resendBody.message.slice(0, 200)
          : undefined,
    });
    recordMetric("feedback.submitted", 1, {
      outcome: "provider_error",
      entity_type: entityTag,
    });
    recordMetric("feedback.email_duration_ms", durationMs, {
      outcome: "provider_error",
    });
    return failure("FEEDBACK_SEND_FAILED");
  }

  recordMetric("feedback.submitted", 1, {
    outcome: "success",
    entity_type: entityTag,
  });
  recordMetric("feedback.email_duration_ms", durationMs, {
    outcome: "success",
  });
  return new Response(
    JSON.stringify({
      ok: true,
      id: typeof resendBody?.id === "string" ? resendBody.id : null,
    }),
    { status: 200, headers: BASE_HEADERS },
  );
}
