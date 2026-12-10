"use client";
import React, { useLayoutEffect, useMemo, useRef } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { FootballProvider, useFootball } from "../src/hooks/FootballContext.jsx";
import { StaticRenderContext, useStaticQuery } from "../src/hooks/useStaticRender.js";
import { EntityRouteContext } from "../src/hooks/useEntityRoute.js";
import { ResearchProvider } from "../src/hooks/ResearchContext.jsx";
import { publicPathname, routeEntitySegment, routeExists, routeNeedsSeason } from "../src/services/route-data.js";
import ResourceBootstrap from "../src/components/ResourceBootstrap.jsx";
import { MediaProvider } from "../src/components/MediaContext.jsx";
import PreferencesSync from "../src/components/PreferencesSync.jsx";
import AccountSync from "../src/components/AccountSync.jsx";
import AccountOnboarding from "../src/components/AccountOnboarding.jsx";
import WebVitalsReporter from "../src/components/WebVitalsReporter.jsx";
import { useBackMemory } from "../src/services/back-navigation.js";
import { seedBootstrapResources } from "../src/services/resources.js";
import LoadingPage from "../src/components/LoadingPage.jsx";
import DetailsSeed from "../src/components/DetailsSeed.jsx";

const ENTITY_BOOTSTRAPPED_PATHS = new Set(["/joueurs", "/clubs", "/matchs"]);
const DIRECTORY_BOOTSTRAPPED_PATHS = new Set([
  "/power-ranking",
  "/classement-joueurs",
  "/competitions",
  "/nations",
  "/archives",
  "/clubs",
  "/joueurs",
]);

function routeHasServerBootstrap(rawPathname, params) {
  if (/^\/loc\/[a-z]{2}\/(?:home-shell|(?:joueurs|clubs|matchs)\/s)(?:\/|$)/.test(rawPathname || "")) {
    return false;
  }
  const normalized = publicPathname(rawPathname);
  if (normalized === "/") return true;
  if (DIRECTORY_BOOTSTRAPPED_PATHS.has(normalized)) return true;
  if (normalized === "/matchs") return true;
  if (
    ENTITY_BOOTSTRAPPED_PATHS.has(normalized) &&
    (Boolean(params?.get("id")) || Boolean(routeEntitySegment(rawPathname)?.id))
  ) {
    return true;
  }
  return false;
}

/**
 * Persistent app providers (RootLayout) + lightweight route-level BootstrapSeed (#340 / VI-187).
 * - In RootLayout (`!home && !scoped`): `<DataProviders>` stays permanently mounted across every
 *   soft navigation (`/`, `/joueurs`, `/clubs`, `/matchs`, `/competitions`, etc.) so `manifest`,
 *   `client`, `preferences`, and in-memory payloads are never destroyed on route transitions.
 * - In server-bootstrapped pages (`home` or `scoped`): `<BootstrapSeed>` seeds SSR payloads into
 *   the shared cache and (only on cold SSR hydration before the persistent provider has `manifest`)
 *   provides the initial request-scoped SSR context for zero-skeleton byte-0 paint.
 */
export default function Providers({
  children,
  bootstrap,
  home = false,
  scoped = false,
  entity = false,
  renderedAt = null,
  staticQuery = "",
  details = null,
  detailsLang = null,
}) {
  const rawPathname = usePathname();
  const pathname = publicPathname(rawPathname);
  // A static page (renderedAt given by its route): hydrate as its HTML was made, without the query (GH #439).
  // `staticQuery`: the part of the address the HTML was made with (src/server/listing-route.jsx).
  const staticRender = useMemo(
    () => (renderedAt == null ? null : { renderedAt, query: staticQuery ? new URLSearchParams(staticQuery) : null }),
    [renderedAt, staticQuery],
  );
  if (home || scoped) {
    const seed = (
      <BootstrapSeed rawPathname={rawPathname} pathname={pathname} bootstrap={bootstrap}>
        {children}
      </BootstrapSeed>
    );
    // A player's, a club's or a match's own page (`entity`) tells its bars so: the path cannot, it differs
    // between Vercel's render and the browser's (src/hooks/useEntityRoute.js).
    const routed = entity ? <EntityRouteContext.Provider value={true}>{seed}</EntityRouteContext.Provider> : seed;
    // A page's own details pack (a non-French listing page, src/server/listing-route.jsx). Seeded here rather than by
    // the route: a page that imports DetailsSeed itself gets chunks of its own, a copy of its directory's code (35 KB
    // gzip over CI's JavaScript budget, 10 December 2026).
    const page = details && detailsLang ? <DetailsSeed lang={detailsLang} details={details}>{routed}</DetailsSeed> : routed;
    return staticRender ? <StaticRenderContext.Provider value={staticRender}>{page}</StaticRenderContext.Provider> : page;
  }
  useBackMemory();
  if (!routeExists(pathname)) return children;
  return (
    <DataProviders rawPathname={rawPathname} pathname={pathname} bootstrap={bootstrap} persistent>
      {children}
    </DataProviders>
  );
}

function BootstrapSeed({ children, rawPathname, pathname, bootstrap }) {
  const outer = useFootball();
  const seeded = Boolean(bootstrap?.resources?.manifest);
  // Freeze initial ownership across hydration so cold SSR `/` or entity pages never remount
  // once the outer persistent provider warms up from the seeded resource cache.
  const ownsInitialProvidersRef = useRef(null);
  if (ownsInitialProvidersRef.current === null) {
    ownsInitialProvidersRef.current = seeded && !outer?.manifest;
  }

  // Child useLayoutEffect runs before parent useEffect, warming the shared cache synchronously
  // before the persistent outer FootballProvider initiates any network manifest read.
  useLayoutEffect(() => {
    if (bootstrap) seedBootstrapResources(bootstrap);
  }, [bootstrap]);

  if (ownsInitialProvidersRef.current) {
    return (
      <DataProviders rawPathname={rawPathname} pathname={pathname} bootstrap={bootstrap}>
        {children}
      </DataProviders>
    );
  }
  if (!outer?.manifest) {
    return <LoadingPage href={outer?.href} />;
  }
  if (bootstrap) {
    return (
      <ResourceBootstrap bootstrap={bootstrap}>
        <MediaProvider media={bootstrap.media}>{children}</MediaProvider>
      </ResourceBootstrap>
    );
  }
  return children;
}

function DataProviders({ children, rawPathname, pathname, bootstrap, persistent = false }) {
  const params = useStaticQuery(useSearchParams());
  const deferToPageBootstrap = persistent && routeHasServerBootstrap(rawPathname || pathname, params);
  return (
    <ResourceBootstrap bootstrap={bootstrap}>
      <MediaProvider media={bootstrap?.media}>
        <FootballProvider
          loadData={routeNeedsSeason(pathname, params)}
          initialState={bootstrap?.state}
          passthroughWhileBootstrapping={deferToPageBootstrap}
        >
          <ResearchProvider initialState={bootstrap?.state}>
            {persistent && <PreferencesSync />}
            {persistent && <AccountSync />}
            {persistent && <AccountOnboarding />}
            {persistent && <WebVitalsReporter />}
            {children}
          </ResearchProvider>
        </FootballProvider>
      </MediaProvider>
    </ResourceBootstrap>
  );
}
