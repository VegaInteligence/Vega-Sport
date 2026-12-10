import "../../../../../../src/research.css";
import Page from "../../../../../../src/views/PlayersPage.jsx";
import Providers from "../../../../../providers.jsx";
import { buildDirectoryMetadata } from "../../../../../../src/server/entity-route.jsx";

// Build-time static shell for client-side soft navigations (`RSC: 1`) to `/joueurs` & `/joueurs?id=...`:
// eliminates 2-3s blocking ISR cold misses on entity clicks while cold HTML loads still use `/e/[id]`.
// No server data: `Providers scoped` without a bootstrap waits for the layout's manifest (see home-shell/page.jsx).
export const dynamic = "force-static";

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("player", params);
}

export default function PlayersShellPage() {
  return (
    <Providers scoped>
      <Page />
    </Providers>
  );
}
