import { cache } from "react";
import Providers from "../../app/providers.jsx";
import { prepareDirectoryBootstrap } from "./directory-bootstrap.js";

const loadDirectoryBootstrap = cache(async (kind) => prepareDirectoryBootstrap(kind));

export async function renderDirectoryRoute(kind, Page) {
  const bootstrap = await loadDirectoryBootstrap(kind);
  // These pages are static (force-static, ISR): their HTML is made without the query, at this time (GH #439).
  return (
    <Providers scoped bootstrap={bootstrap} renderedAt={bootstrap?.createdAt ?? Date.now()}>
      <Page />
    </Providers>
  );
}
