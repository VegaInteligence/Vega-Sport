import { cache } from "react";
import Page from "../../src/views/PlayersPage.jsx";
import Providers from "../providers.jsx";
import {
  prepareEntityBootstrap,
  resolveEntityId,
} from "../../src/server/entity-bootstrap.js";
import {
  entityJsonLd,
  entityMetadata,
  safeJsonLd,
} from "../../src/server/seo.js";
import { getServerLanguage } from "../../src/i18n/server.js";

const first = (value) => (Array.isArray(value) ? value[0] : value) || "";

const loadPlayerBootstrap = cache(async (id, season, v) => {
  const params = new URLSearchParams();
  if (id) params.set("id", id);
  if (season) params.set("season", season);
  if (v) params.set("v", v);
  return prepareEntityBootstrap("player", params);
});

export async function generateMetadata({ searchParams }) {
  const [values, lang] = await Promise.all([searchParams, getServerLanguage()]);
  const id = resolveEntityId("player", first(values?.id));
  const bootstrap = id
    ? await loadPlayerBootstrap(id, first(values?.season), first(values?.v))
    : null;
  return entityMetadata("player", id, bootstrap?.entityReady || null, lang);
}

export default async function PlayersRoute({ searchParams }) {
  const values = await searchParams;
  const id = resolveEntityId("player", first(values?.id));
  const bootstrap = id
    ? await loadPlayerBootstrap(id, first(values?.season), first(values?.v))
    : null;
  const ld = entityJsonLd("player", id, bootstrap?.entityReady || null);
  return (
    <>
      {ld && (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: safeJsonLd(ld) }}
        />
      )}
      <Providers scoped bootstrap={bootstrap}>
        <Page />
      </Providers>
    </>
  );
}
