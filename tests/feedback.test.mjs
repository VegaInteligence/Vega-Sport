import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

import {
  DEFAULT_FROM_EMAIL,
  MAX_BODY,
  RATE_MAX_PER_IP,
  RATE_WINDOW_MS,
  RESEND_ENDPOINT,
  __resetFeedbackRateLimitForTests,
  buildFeedbackEmail,
  handleFeedbackRequest,
  parseRecipients,
  resolveFromEmail,
  sanitizePagePath,
} from "../dashboard/frontend/src/server/feedback.js";
import { compile } from "./support/render-component.mjs";
import enMessages from "../dashboard/frontend/src/i18n/messages/en.js";
import frMessages from "../dashboard/frontend/src/i18n/messages/fr.js";
import { translate } from "../dashboard/frontend/src/i18n/engine.js";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const requireDashboard = createRequire(path.join(ROOT, "dashboard/package.json"));
const React = requireDashboard("react");
const { renderToStaticMarkup } = requireDashboard("react-dom/server");

const SITE = "https://vegasport.vercel.app";
const SAME_ORIGIN = {
  "sec-fetch-site": "same-origin",
  origin: SITE,
  "content-type": "application/json",
  "x-forwarded-for": "203.0.113.10",
};
const VALID_ENV = {
  RESEND_API_KEY: "re_test_123456",
  FEEDBACK_TO_EMAILS: "owner1@example.com, owner2@example.com",
  FEEDBACK_FROM_EMAIL: "Vega Sport <feedback@vegasport.example>",
  NEXT_PUBLIC_SITE_URL: SITE,
};

function makeRequest(
  body,
  { method = "POST", path: urlPath = "/api/feedback", headers = SAME_ORIGIN } = {},
) {
  const payload = typeof body === "string" ? body : JSON.stringify(body);
  return new Request(`${SITE}${urlPath}`, {
    method,
    headers,
    body: method === "GET" || method === "HEAD" ? undefined : payload,
  });
}

test("parseRecipients and resolveFromEmail validate, trim, and deduplicate addresses", () => {
  assert.deepEqual(
    parseRecipients(" Alice@Example.com, bob@example.com ; alice@example.com , invalid , x\r\n@y.com "),
    ["Alice@Example.com", "bob@example.com"],
  );
  assert.deepEqual(parseRecipients(""), []);
  assert.equal(resolveFromEmail(""), DEFAULT_FROM_EMAIL);
  assert.equal(resolveFromEmail("bad\r\nheader@example.com"), DEFAULT_FROM_EMAIL);
  assert.equal(
    resolveFromEmail("Vega Sport <feedback@example.com>"),
    "Vega Sport <feedback@example.com>",
  );
  assert.equal(sanitizePagePath("/joueurs?id=p_abc123"), "/joueurs?id=p_abc123");
  assert.equal(sanitizePagePath("//evil.example/phish"), "/");
  assert.equal(sanitizePagePath("https://evil.example"), "/");
});

test("POST /api/feedback rejects wrong method, query string, cross-origin, bad content-type, and oversized bodies", async () => {
  __resetFeedbackRateLimitForTests();
  const calls = [];
  const fetchStub = async () => {
    calls.push(1);
    return Response.json({ id: "em_1" });
  };

  const getRes = await handleFeedbackRequest(
    makeRequest(null, { method: "GET" }),
    { env: VALID_ENV, fetch: fetchStub },
  );
  assert.equal(getRes.status, 405);
  assert.equal(getRes.headers.get("allow"), "POST");

  const queryRes = await handleFeedbackRequest(
    makeRequest({ message: "Wrong goals count" }, { path: "/api/feedback?x=1" }),
    { env: VALID_ENV, fetch: fetchStub },
  );
  assert.equal(queryRes.status, 400);

  for (const badHeaders of [
    { "sec-fetch-site": "cross-site", origin: "https://evil.example", "content-type": "application/json" },
    { origin: "https://evil.example", "content-type": "application/json" },
    { "content-type": "application/json" },
  ]) {
    const res = await handleFeedbackRequest(
      makeRequest({ message: "Wrong goals count" }, { headers: badHeaders }),
      { env: VALID_ENV, fetch: fetchStub },
    );
    assert.equal(res.status, 403);
  }

  const badType = await handleFeedbackRequest(
    makeRequest('{"message":"Wrong goals count"}', {
      headers: { ...SAME_ORIGIN, "content-type": "text/plain" },
    }),
    { env: VALID_ENV, fetch: fetchStub },
  );
  assert.equal(badType.status, 415);

  const oversized = await handleFeedbackRequest(
    makeRequest(JSON.stringify({ message: "a".repeat(MAX_BODY + 100) })),
    { env: VALID_ENV, fetch: fetchStub },
  );
  assert.equal(oversized.status, 413);
  assert.equal(calls.length, 0);
});

test("POST /api/feedback validates payload, respects honeypot, and surfaces 503 when unconfigured", async () => {
  __resetFeedbackRateLimitForTests();
  const calls = [];
  const metrics = [];
  const fetchStub = async () => {
    calls.push(1);
    return Response.json({ id: "em_1" });
  };
  const recordMetric = (name, value, tags) => metrics.push({ name, value, tags });

  const shortRes = await handleFeedbackRequest(
    makeRequest({ message: "hi" }),
    { env: VALID_ENV, fetch: fetchStub, recordMetric },
  );
  assert.equal(shortRes.status, 400);

  const badMood = await handleFeedbackRequest(
    makeRequest({ message: "Wrong stats on card", mood: "angry" }),
    { env: VALID_ENV, fetch: fetchStub, recordMetric },
  );
  assert.equal(badMood.status, 400);

  const badEntity = await handleFeedbackRequest(
    makeRequest({ message: "Wrong stats on card", entityType: "referee" }),
    { env: VALID_ENV, fetch: fetchStub, recordMetric },
  );
  assert.equal(badEntity.status, 400);

  // Honeypot returns 200 without sending email.
  const honeypotRes = await handleFeedbackRequest(
    makeRequest({ message: "Buy cheap clicks", website: "https://spam.example" }),
    { env: VALID_ENV, fetch: fetchStub, recordMetric },
  );
  assert.equal(honeypotRes.status, 200);
  assert.deepEqual(await honeypotRes.json(), { ok: true });
  assert.equal(calls.length, 0);
  assert.equal(metrics.at(-1)?.tags?.outcome, "honeypot");

  // Missing RESEND_API_KEY or FEEDBACK_TO_EMAILS returns 503 FEEDBACK_UNAVAILABLE.
  const missingKey = await handleFeedbackRequest(
    makeRequest({ message: "Missing assists on player page", entityType: "player" }),
    { env: { FEEDBACK_TO_EMAILS: "owner1@example.com" }, fetch: fetchStub, recordMetric },
  );
  assert.equal(missingKey.status, 503);
  assert.equal((await missingKey.json()).error.code, "FEEDBACK_UNAVAILABLE");
  assert.equal(calls.length, 0);
});

test("POST /api/feedback sends one Resend email to both configured recipients and escapes HTML", async () => {
  __resetFeedbackRateLimitForTests();
  const requests = [];
  const metrics = [];
  const fetchStub = async (url, init) => {
    requests.push({
      url,
      method: init.method,
      headers: init.headers,
      body: JSON.parse(init.body),
    });
    return Response.json({ id: "re_email_42" }, { status: 200 });
  };

  const res = await handleFeedbackRequest(
    makeRequest({
      message: 'Page: /joueurs?id=p_abc123\n\nWhat looks wrong: <script>alert(1)</script> wrong height',
      mood: "sad",
      page: "/joueurs?id=p_abc123",
      entityType: "player",
      entityName: "Kylian\r\nMbappé",
      entityId: "p_abc123",
      lang: "en",
      website: "",
    }),
    {
      env: VALID_ENV,
      fetch: fetchStub,
      now: () => Date.UTC(2026, 11, 7, 9, 0, 0),
      recordMetric: (name, value, tags) => metrics.push({ name, value, tags }),
    },
  );

  assert.equal(res.status, 200);
  assert.equal(res.headers.get("cache-control"), "no-store");
  assert.deepEqual(await res.json(), { ok: true, id: "re_email_42" });

  assert.equal(requests.length, 1);
  const req = requests[0];
  assert.equal(req.url, RESEND_ENDPOINT);
  assert.equal(req.method, "POST");
  assert.equal(req.headers.authorization, "Bearer re_test_123456");
  assert.equal(req.body.from, "Vega Sport <feedback@vegasport.example>");
  assert.deepEqual(req.body.to, ["owner1@example.com", "owner2@example.com"]);
  assert.doesNotMatch(req.body.subject, /[\r\n]/);
  assert.match(req.body.subject, /Kylian Mbappé/);
  assert.match(req.body.subject, /😞/);
  assert.match(req.body.text, /https:\/\/vegasport\.vercel\.app\/joueurs\?id=p_abc123/);
  assert.match(req.body.html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.doesNotMatch(req.body.html, /<script>/);

  assert.ok(
    metrics.some((m) => m.name === "feedback.submitted" && m.tags?.outcome === "success" && m.tags?.entity_type === "player"),
  );
  assert.ok(
    metrics.some((m) => m.name === "feedback.email_duration_ms" && m.tags?.outcome === "success"),
  );
});

test("POST /api/feedback handles Resend errors, network failures, and per-IP rate limiting", async () => {
  __resetFeedbackRateLimitForTests();
  const providerFail = await handleFeedbackRequest(
    makeRequest({ message: "Club crest is outdated", entityType: "club" }),
    {
      env: VALID_ENV,
      fetch: async () =>
        new Response(JSON.stringify({ name: "validation_error", message: "Domain not verified" }), {
          status: 403,
        }),
    },
  );
  assert.equal(providerFail.status, 502);
  assert.equal((await providerFail.json()).error.code, "FEEDBACK_SEND_FAILED");

  const netFail = await handleFeedbackRequest(
    makeRequest({ message: "Club crest is outdated", entityType: "club" }),
    {
      env: VALID_ENV,
      fetch: async () => {
        throw new Error("socket hang up");
      },
    },
  );
  assert.equal(netFail.status, 502);

  __resetFeedbackRateLimitForTests();
  let clock = 1_000_000;
  for (let i = 0; i < RATE_MAX_PER_IP; i++) {
    const ok = await handleFeedbackRequest(
      makeRequest({ message: `Feedback item #${i + 1}`, entityType: "club" }),
      {
        env: VALID_ENV,
        fetch: async () => Response.json({ id: `id_${i}` }),
        now: () => clock,
      },
    );
    assert.equal(ok.status, 200);
  }
  const limited = await handleFeedbackRequest(
    makeRequest({ message: "One too many", entityType: "club" }),
    {
      env: VALID_ENV,
      fetch: async () => Response.json({ id: "never" }),
      now: () => clock,
    },
  );
  assert.equal(limited.status, 429);
  assert.ok(Number(limited.headers.get("retry-after")) >= 1);

  // After window expires, requests are allowed again.
  clock += RATE_WINDOW_MS + 1;
  const recovered = await handleFeedbackRequest(
    makeRequest({ message: "After cooldown window", entityType: "club" }),
    {
      env: VALID_ENV,
      fetch: async () => Response.json({ id: "recovered" }),
      now: () => clock,
    },
  );
  assert.equal(recovered.status, 200);
});

test("buildFeedbackEmail formats overview and competition context cleanly", () => {
  const compEmail = buildFeedbackEmail({
    message: "Missing club in Ligue 1 standings",
    mood: null,
    page: "/competitions?id=l_3FJFUl",
    entityType: "competition",
    entityName: "Ligue 1",
    entityId: "l_3FJFUl",
    lang: "fr",
    siteUrl: SITE,
    submittedAt: "2026-12-07T09:00:00.000Z",
  });
  assert.match(compEmail.subject, /Competition: Ligue 1/);
  assert.match(compEmail.text, /Sentiment: Not selected/);

  const overviewEmail = buildFeedbackEmail({
    message: "Match of the week card date looks off",
    mood: "neutral",
    page: "/",
    entityType: "overview",
    entityName: "",
    entityId: "",
    lang: "en",
    siteUrl: SITE,
    submittedAt: "2026-12-07T09:00:00.000Z",
  });
  assert.match(overviewEmail.subject, /Overview \(\/\)/);
  assert.match(overviewEmail.text, /Sentiment: 😐 Neutral/);

  const fantasyEmail = buildFeedbackEmail({
    message: "FPL standings row looks wrong",
    mood: "sad",
    page: "/clubs?clubsView=fantasy",
    entityType: "fantasy",
    entityName: "FPL · Mainoo Can't be Moved",
    entityId: "fpl",
    lang: "fr",
    siteUrl: SITE,
    submittedAt: "2026-12-07T09:00:00.000Z",
  });
  assert.match(fantasyEmail.subject, /Fantasy: FPL · Mainoo Can't be Moved/);
});

test("PageFeedback helpers and SSR trigger render cleanly and Players/Clubs views wire PageFeedback", async () => {
  let activeMessages = enMessages;
  let activeLang = "en";
  const mod = await compile("components/PageFeedback.jsx", {
    "./UI.jsx": { Modal: ({ children }) => React.createElement("div", null, children) },
    "../i18n/I18nProvider.jsx": {
      useI18n: () => ({
        lang: activeLang,
        t: (key, vars) => translate(activeMessages, key, vars),
      }),
    },
    "../services/route-data.js": { publicPathname: (p) => p },
  });

  const tEn = (key, vars) => translate(enMessages, key, vars);
  const prefill = mod.buildFeedbackPrefill(tEn, "/joueurs?id=p_abc123");
  assert.equal(prefill, "Page: /joueurs?id=p_abc123\n\nWhat looks wrong: ");
  assert.equal(mod.hasFeedbackMessage(prefill, prefill), false);
  assert.equal(mod.hasFeedbackMessage(`${prefill} `, prefill), false);
  assert.equal(mod.hasFeedbackMessage(`${prefill}a`, prefill), false);
  assert.equal(mod.hasFeedbackMessage(`${prefill}Wrong goals`, prefill), true);
  assert.equal(mod.hasFeedbackMessage("Completely custom text", prefill), true);

  const htmlEn = renderToStaticMarkup(
    React.createElement(mod.default, {
      entityType: "player",
      entityName: "Kylian Mbappé",
      entityId: "p_abc123",
      fallbackPath: "/joueurs",
    }),
  );
  assert.match(htmlEn, /Something look wrong\? Tell us/);

  activeMessages = frMessages;
  activeLang = "fr";
  const htmlFr = renderToStaticMarkup(
    React.createElement(mod.default, {
      entityType: "club",
      fallbackPath: "/clubs",
    }),
  );
  assert.match(htmlFr, /Quelque chose semble incorrect \? Dites-le-nous/);

  const css = fs.readFileSync(
    path.join(ROOT, "dashboard/frontend/src/components/PageFeedback.module.css"),
    "utf8",
  );
  assert.match(css, /\.footer\s*\{[^}]*justify-content:\s*center/s);

  for (const rel of [
    "dashboard/frontend/src/views/OverviewPage.jsx",
    "dashboard/frontend/src/views/CompetitionsPage.jsx",
    "dashboard/frontend/src/views/PlayersPage.jsx",
    "dashboard/frontend/src/views/PlayerMatchesPage.jsx",
    "dashboard/frontend/src/views/ClubsPage.jsx",
    "dashboard/frontend/src/components/FantasyClubDashboard.jsx",
    "dashboard/frontend/src/components/PlayerDirectory.jsx",
    "dashboard/frontend/src/components/ResearchUI.jsx",
  ]) {
    const src = fs.readFileSync(path.join(ROOT, rel), "utf8");
    assert.match(src, /<PageFeedback\b/, `${rel} must render PageFeedback`);
  }

  const playersSrc = fs.readFileSync(
    path.join(ROOT, "dashboard/frontend/src/views/PlayersPage.jsx"),
    "utf8",
  );
  assert.match(playersSrc, /\{id && \(\s*<PageFeedback\b/s, "PlayersPage must gate PageFeedback to player/id pages");

  const clubsSrc = fs.readFileSync(
    path.join(ROOT, "dashboard/frontend/src/views/ClubsPage.jsx"),
    "utf8",
  );
  assert.match(
    clubsSrc,
    /\{\(selected \|\| fromStandings\) && \(\s*<PageFeedback\b/s,
    "ClubsPage must gate PageFeedback to club/id pages",
  );
});
