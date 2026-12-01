import { cache } from "react";
import Providers from "../../app/providers.jsx";
import DetailsSeed from "../components/DetailsSeed.jsx";
import { prepareEntityBootstrap, resolveEntityId } from "./entity-bootstrap.js";
import { entityJsonLd, entityMetadata, safeJsonLd } from "./seo.js";
import { loadServerDetails } from "../i18n/details-server.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../i18n/config.js";

const first = (value) => (Array.isArray(value) ? value[0] : value) || "";

const loadEntityBootstrap = cache(async (kind, id, season, v) => {
  const params = new URLSearchParams();
  if (id) params.set("id", id);
  if (season) params.set("season", season);
  if (v) params.set("v", v);
  return prepareEntityBootstrap(kind, params);
});

export async function buildDirectoryMetadata(kind, params) {
  const lang = normalizeLanguage((await params)?.lang) || DEFAULT_LANGUAGE;
  return entityMetadata(kind, null, null, lang);
}

export async function buildStaticEntityMetadata(kind, params) {
  const resolved = await params;
  const lang = normalizeLanguage(resolved?.lang) || DEFAULT_LANGUAGE;
  const id = resolveEntityId(kind, resolved?.id);
  const bootstrap = id ? await loadEntityBootstrap(kind, id, "", "") : null;
  return entityMetadata(kind, id, bootstrap?.entityReady || null, lang);
}

export async function buildDynamicEntityMetadata(kind, params, searchParams) {
  const [resolved, values] = await Promise.all([params, searchParams]);
  const lang = normalizeLanguage(resolved?.lang) || DEFAULT_LANGUAGE;
  const id = resolveEntityId(kind, first(values?.id));
  const bootstrap = id
    ? await loadEntityBootstrap(kind, id, first(values?.season), first(values?.v))
    : null;
  return entityMetadata(kind, id, bootstrap?.entityReady || null, lang);
}

export async function renderEntityRoute(kind, Page, { lang, id, season = "", v = "" }) {
  const safeLang = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  const safeId = resolveEntityId(kind, id);
  const [bootstrap, details] = await Promise.all([
    safeId ? loadEntityBootstrap(kind, safeId, season, v) : null,
    safeLang !== "fr" ? loadServerDetails(safeLang) : null,
  ]);
  const ld = entityJsonLd(kind, safeId, bootstrap?.entityReady || null);
  const content = (
    <Providers scoped bootstrap={bootstrap}>
      <Page />
    </Providers>
  );
  return (
    <>
      {ld && (
        <script
          type="application/ld+json"
          dangerouslySetInnerHTML={{ __html: safeJsonLd(ld) }}
        />
      )}
      {details ? (
        <DetailsSeed lang={safeLang} details={details}>
          {content}
        </DetailsSeed>
      ) : (
        content
      )}
    </>
  );
}
