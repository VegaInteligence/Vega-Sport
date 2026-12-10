// The site's security headers (next.config.mjs, headers()). The content security policy
// is report-only: it observes, it never blocks (tests/security-headers.test.mjs), except
// for the few directives that cannot break a page (BLOCKING_DIRECTIVES). Its reports go to
// app/api/csp-report, which writes them to the function logs.
import { API_ORIGIN } from "./src/api-origin.js";
import { allStadiumPlans } from "./src/services/stadium-plans.js";

export const CSP_REPORT_PATH = "/api/csp-report";
// The live WebSocket: AppSync Events in the stacks' region (infra/aws/deploy.sh, live.yaml).
const LIVE_REALTIME = "wss://*.appsync-realtime-api.us-east-2.amazonaws.com";
// The stadium's 3D map (components/StadiumMap.jsx): MapLibre's pinned release, its tiles.
const MAPLIBRE = "https://unpkg.com/maplibre-gl@5.6.2/";
const MAP_TILES = "https://tiles.openfreemap.org";
// Vercel's toolbar and comments, injected on preview deployments only.
const VERCEL_LIVE = "https://vercel.live";
// Official broadcaster highlights (components/MatchHighlights.jsx): privacy-enhanced
// iframe mounted on click only and canonical thumbnails (YouTube + VK Video / Bilibili ready).
const YOUTUBE_EMBED = "https://www.youtube-nocookie.com";
const YOUTUBE_THUMB = "https://i.ytimg.com";
const VK_VIDEO_EMBED = "https://vkvideo.ru";
const VK_VIDEO_THUMBS = ["https://*.userapi.com", "https://i.mycdn.me"];
const BILIBILI_EMBED = "https://player.bilibili.com";
const BILIBILI_THUMB = "https://*.hdslb.com";

const origins = (values) => [...new Set(values.filter(Boolean))];
function apiOrigins(env) {
  const configured = (() => {
    try {
      return env.NEXT_PUBLIC_API_ORIGIN
        ? new URL(env.NEXT_PUBLIC_API_ORIGIN).origin
        : "";
    } catch {
      return "";
    }
  })();
  // The image copies are addressed on API_ORIGIN whatever the configured origin.
  return origins([configured, API_ORIGIN]);
}
const plans = allStadiumPlans();
const framed = origins(
  plans
    .filter((plan) => plan.embedded && !plan.imageUrl)
    .map((plan) => new URL(plan.url).origin),
);
const locating = origins(
  plans
    .filter((plan) => plan.allowGeolocation)
    .map((plan) => new URL(plan.url).origin),
);

// Blocked whatever CSP_ENFORCE says, as the full policy writes them: no plugin, no <base>
// from elsewhere, no framing by another site, no form sent to another site (each form of
// the site is sent by script to the site itself; Google's sign-in is a navigation). The
// rest, scripts first, only observes until nonces exist.
export const BLOCKING_DIRECTIVES = ["object-src", "base-uri", "frame-ancestors", "form-action"];

function cspDirectives(env) {
  const development = env.NODE_ENV === "development";
  const preview = env.VERCEL_ENV === "preview";
  const api = apiOrigins(env);
  const toolbar = preview ? [VERCEL_LIVE] : [];
  const directives = {
    "default-src": ["'self'"],
    // 'unsafe-inline': Next's inline payload scripts and the layout's three boot scripts,
    // without nonces (they would make every page dynamic). Eval: React in development only.
    "script-src": [
      "'self'",
      "'unsafe-inline'",
      ...(development ? ["'unsafe-eval'"] : []),
      MAPLIBRE,
      ...toolbar,
    ],
    // Server-rendered style attributes and MapLibre's stylesheet.
    "style-src": ["'self'", "'unsafe-inline'", MAPLIBRE, ...toolbar],
    "img-src": [
      "'self'",
      "data:",
      "blob:",
      ...api,
      YOUTUBE_THUMB,
      ...VK_VIDEO_THUMBS,
      BILIBILI_THUMB,
      ...(preview ? [VERCEL_LIVE, "https://vercel.com"] : []),
    ],
    "font-src": [
      "'self'",
      ...(preview ? [VERCEL_LIVE, "https://assets.vercel.com"] : []),
    ],
    "connect-src": [
      "'self'",
      ...api,
      LIVE_REALTIME,
      MAP_TILES,
      ...(development ? ["ws:"] : []),
      ...(preview ? [VERCEL_LIVE, "wss://ws-us3.pusher.com"] : []),
    ],
    // MapLibre runs its tile worker from a blob: URL.
    "worker-src": ["'self'", "blob:"],
    "frame-src": [
      ...framed,
      YOUTUBE_EMBED,
      VK_VIDEO_EMBED,
      BILIBILI_EMBED,
      ...toolbar,
    ],
    "manifest-src": ["'self'"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
    "report-uri": [CSP_REPORT_PATH],
    "report-to": ["csp"],
  };
  return directives;
}

const policy = (entries) => entries.map(([name, values]) => `${name} ${values.join(" ")}`).join("; ");

export function contentSecurityPolicy(env = process.env) {
  return policy(Object.entries(cspDirectives(env)));
}

/** The part of the policy that blocks by default (BLOCKING_DIRECTIVES), without reports:
 * the full policy, observing, already reports what it would block. */
export function blockingSecurityPolicy(env = process.env) {
  const directives = cspDirectives(env);
  return policy(BLOCKING_DIRECTIVES.map((name) => [name, directives[name]]));
}

export function securityHeaders(env = process.env) {
  const enforceCsp = env?.CSP_ENFORCE === "1" || env?.CSP_ENFORCE === "true";
  return [
    {
      key: "Strict-Transport-Security",
      value: "max-age=63072000; includeSubDomains",
    },
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    { key: "X-Frame-Options", value: "DENY" },
    {
      key: "Permissions-Policy",
      value: [
        "camera=()",
        "microphone=()",
        `geolocation=(${locating.map((origin) => `"${origin}"`).join(" ")})`,
        "payment=()",
        "usb=()",
        "browsing-topics=()",
      ].join(", "),
    },
    ...(enforceCsp
      ? [{ key: "Content-Security-Policy", value: contentSecurityPolicy(env) }]
      : [
          { key: "Content-Security-Policy", value: blockingSecurityPolicy(env) },
          { key: "Content-Security-Policy-Report-Only", value: contentSecurityPolicy(env) },
        ]),
    { key: "Reporting-Endpoints", value: `csp="${CSP_REPORT_PATH}"` },
  ];
}
