import "../../../../../../src/research.css";
import "../../../../../../src/club-profile.css";
import Page from "../../../../../../src/views/ClubsPage.jsx";
import Providers from "../../../../../providers.jsx";
import { buildDirectoryMetadata } from "../../../../../../src/server/entity-route.jsx";

// Build-time static shell for client-side soft navigations (`RSC: 1`) to `/clubs` & `/clubs?id=...`:
// eliminates 1-4s blocking ISR cold misses on club clicks while cold HTML loads still use `/e/[id]`.
// No server data: `Providers scoped` without a bootstrap waits for the layout's manifest (see home-shell/page.jsx).
export const dynamic = "force-static";

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("club", params);
}

export default function ClubsShellPage() {
  return (
    <Providers scoped>
      <Page />
    </Providers>
  );
}
