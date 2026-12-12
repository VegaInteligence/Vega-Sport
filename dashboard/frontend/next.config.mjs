import path from "node:path";
import { fileURLToPath } from "node:url";
import { securityHeaders } from "./security-headers.mjs";
import { buildFlags } from "./src/services/account-switch.js";
import { feedbackConfigured } from "./src/server/feedback.js";
const directory = path.dirname(fileURLToPath(import.meta.url));
/** @type {import('next').NextConfig} */
const config = {
  distDir: process.env.NODE_ENV === "development" ? ".next-dev" : ".next",
  poweredByHeader: false,
  // Accounts (VI-38): two flags frozen into the bundle, never a setting's value (account-switch.js).
  env: { ...buildFlags(), NEXT_PUBLIC_VEGA_FEEDBACK: feedbackConfigured() ? "1" : "" },
  // « Données & méthode » was removed (VI-41): old links land on the home page.
  // /calendrier redirects to /matchs at the edge (eliminates dynamic SSR hop).
  // When NEXT_PUBLIC_API_ORIGIN is set, also redirect public read-API routes at the CDN edge
  // so legacy/direct `/api/*` calls never wake a `cle1` serverless function just to emit a 307.
  async redirects() {
    const base = [
      { source: "/methode", destination: "/", permanent: false },
      { source: "/calendrier", destination: "/matchs", permanent: false },
      { source: "/site.webmanifest", destination: "/manifest.webmanifest", permanent: true },
    ];
    let apiOrigin = "";
    try {
      const raw = (process.env.NEXT_PUBLIC_API_ORIGIN || "").trim();
      if (raw) {
        const parsed = new URL(raw);
        if (parsed.protocol === "https:" && /^d[a-z0-9]+\.cloudfront\.net$/.test(parsed.hostname)) {
          apiOrigin = parsed.origin;
        }
      }
    } catch {}
    if (!apiOrigin) return base;
    const edgeApiRoutes = [
      "/api/fixtures",
      "/api/fixtures/:path*",
      "/api/standings",
      "/api/matchdays",
      "/api/read/:path*",
      "/api/rankings/:path*",
      "/api/forecasts/:path*",
      "/api/matches/:path*",
      "/api/players/:path*",
      "/api/clubs/:path*",
      "/api/nations",
      "/api/nations/:path*",
      "/api/dashboard/:path*",
      "/api/competitions",
      "/api/search",
      "/api/status",
      "/api/archives/:path*",
      "/api/cups/:path*",
      "/api/cup-index",
      "/api/cup-snapshot",
      "/api/league-history",
      "/api/club-facts",
      "/api/club-links",
      "/api/player-market-values",
    ];
    return [
      ...base,
      ...edgeApiRoutes.map((source) => ({
        source,
        destination: `${apiOrigin}${source}`,
        permanent: false,
      })),
    ];
  },
  // Every response, pages, routes and static files alike (security-headers.mjs),
  // plus long-lived Cache-Control for static public assets.
  async headers() {
    return [
      { source: "/:path*", headers: securityHeaders() },
      {
        source: "/fonts/:path*",
        headers: [
          { key: "Cache-Control", value: "public, max-age=31536000, immutable" },
        ],
      },
      {
        source: "/trophies/:path*",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=2592000, stale-while-revalidate=86400",
          },
        ],
      },
      {
        source: "/branding/vega/:path*",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=604800, stale-while-revalidate=86400",
          },
        ],
      },
      {
        source: "/i18n/:path*",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=86400, stale-while-revalidate=604800",
          },
        ],
      },
      {
        source: "/sitemap.xml",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=3600, s-maxage=3600, stale-while-revalidate=86400",
          },
        ],
      },
      {
        source: "/robots.txt",
        headers: [
          {
            key: "Cache-Control",
            value: "public, max-age=3600, s-maxage=86400, stale-while-revalidate=86400",
          },
        ],
      },
    ];
  },
  reactStrictMode: true,
  // Pass the server's exact initURL into proxy.js so NextResponse.rewrite stays internal even
  // when Next.js is bound to `--hostname 127.0.0.1` (where fetchHostname defaults to `localhost`).
  skipProxyUrlNormalize: true,
  // Reuse visited route segments within the existing four-minute publication
  // revalidation window. Data caches and preference/generation fences still
  // own their freshness; this does not enable new route prefetch requests.
  experimental: { staleTimes: { dynamic: 240 } },
  devIndicators: false,
  outputFileTracingRoot: path.resolve(directory, "../.."),
  turbopack: { root: path.resolve(directory, "../..") },
  // The report and Open Graph images read their fonts from disk (app/api/rapport/image, app/api/og),
  // and SSR RootLayout reads the active non-FR detail dictionary from public/i18n/details/.
  outputFileTracingIncludes: {
    "/*": ["./public/i18n/**"],
    "/api/rapport/image": ["./src/server/fonts/**"],
    "/api/og": ["./src/server/fonts/**"],
  },
  outputFileTracingExcludes: {
    "/*": ["../../data/**/*", "../outputs/**/*", "../.env", "../.env.*"],
  },
};
export default config;
