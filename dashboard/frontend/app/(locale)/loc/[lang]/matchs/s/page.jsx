import "../../../../../../src/match-analysis.css";
import "../../../../../../src/research.css";
import "../../../../../../src/competition-selector.css";
import Page from "../../../../../../src/views/MatchesPage.jsx";
import Providers from "../../../../../providers.jsx";
import { buildDirectoryMetadata } from "../../../../../../src/server/entity-route.jsx";

// Build-time static shell for client-side soft navigations (`RSC: 1`) to `/matchs` & `/matchs?id=...`:
// eliminates 2-3.5s blocking ISR cold misses on match clicks while cold HTML loads still use `/e/[id]`.
// No server data: `Providers scoped` without a bootstrap waits for the layout's manifest (see home-shell/page.jsx).
export const dynamic = "force-static";

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("match", params);
}

export default function MatchesShellPage() {
  return (
    <Providers scoped>
      <Page />
    </Providers>
  );
}
