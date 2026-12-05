import { cache } from "react";
import Providers from "../../app/providers.jsx";
import { prepareDirectoryBootstrap } from "./directory-bootstrap.js";

const loadDirectoryBootstrap = cache(async (kind) => prepareDirectoryBootstrap(kind));

export async function renderDirectoryRoute(kind, Page) {
  const bootstrap = await loadDirectoryBootstrap(kind);
  return (
    <Providers scoped bootstrap={bootstrap}>
      <Page />
    </Providers>
  );
}
