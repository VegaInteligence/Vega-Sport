"use client";
import { usePathname, useSearchParams } from "next/navigation";
import { FootballProvider } from "../src/hooks/FootballContext.jsx";
import { ResearchProvider } from "../src/hooks/ResearchContext.jsx";
import { routeExists, routeNeedsSeason } from "../src/services/route-data.js";
import ResourceBootstrap from "../src/components/ResourceBootstrap.jsx";
import { MediaProvider } from "../src/components/MediaContext.jsx";
import PreferencesSync from "../src/components/PreferencesSync.jsx";
import AccountSync from "../src/components/AccountSync.jsx";
import AccountOnboarding from "../src/components/AccountOnboarding.jsx";
import { useBackMemory } from "../src/services/back-navigation.js";
const SERVER_BOOTSTRAPPED_PATHS = new Set(["/", "/joueurs", "/clubs", "/matchs"]);

export default function Providers({ children, bootstrap, home = false, scoped = false }) {
  const pathname = usePathname();
  const normalized = (pathname || "/").replace(/\/$/, "") || "/";
  useBackMemory();
  // Server-bootstrapped routes supply their own request-scoped initial data from page.jsx.
  if (SERVER_BOOTSTRAPPED_PATHS.has(normalized) && !home && !scoped) return children;
  // An unmatched URL renders the 404 page. The data providers show their
  // children only once a season has loaded, so they are left out there.
  if (!routeExists(pathname)) return children;
  return (
    <DataProviders pathname={pathname} bootstrap={bootstrap}>
      {children}
    </DataProviders>
  );
}
function DataProviders({ children, pathname, bootstrap }) {
  const params = useSearchParams();
  return (
    <ResourceBootstrap bootstrap={bootstrap}>
      <MediaProvider media={bootstrap?.media}>
        <FootballProvider
          loadData={routeNeedsSeason(pathname, params)}
          initialState={bootstrap?.state}
        >
          <ResearchProvider initialState={bootstrap?.state}>
            <PreferencesSync />
            <AccountSync />
            <AccountOnboarding />
            {children}
          </ResearchProvider>
        </FootballProvider>
      </MediaProvider>
    </ResourceBootstrap>
  );
}
