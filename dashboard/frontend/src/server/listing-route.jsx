import { cache } from "react";
import Providers from "../../app/providers.jsx";
import { prepareDirectoryBootstrap } from "./directory-bootstrap.js";
import { listingCanonical, listingDetails, listingMetadata, listingName } from "./seo-listing.js";
import { DEFAULT_LANGUAGE, normalizeLanguage } from "../i18n/config.js";

/* A competition's and a nation's own static page (/competitions?id=, /nations?id=; proxy.js sends their documents
 * here). The view is the directory's, drawn at once for the id: its HTML is made with that one parameter of the
 * address, and its title, description and canonical are its own (tests/seo-listing-pages.test.mjs). */
const ID_PATTERNS = {
  competitions: /^l_(?:[A-Za-z0-9]{6}|v\d{7})$/,
  nations: /^t_(?:[A-Za-z0-9]{6}|v\d{7})$/,
};

const loadBootstrap = cache(async (kind) => prepareDirectoryBootstrap(kind));

function listingId(kind, raw) {
  let id = "";
  try {
    id = decodeURIComponent(raw || "");
  } catch {}
  return ID_PATTERNS[kind]?.test(id) ? id : "";
}

/** `metadata`: the page's own, or null (no name: an id the catalogue does not hold, or a catalogue that could
 *  not be read) and the route then gives the directory's title with `canonical` — the page's own address unless
 *  the catalogue was read and does not hold the id. */
export async function buildListingMetadata(kind, params) {
  const resolved = await params;
  const id = listingId(kind, resolved?.id);
  const lang = normalizeLanguage(resolved?.lang) || DEFAULT_LANGUAGE;
  const bootstrap = id ? await loadBootstrap(kind) : null;
  return {
    metadata: id
      ? listingMetadata(kind, id, listingName(kind, id, bootstrap), lang, listingDetails(kind, id, bootstrap, lang))
      : null,
    canonical: listingCanonical(kind, id, bootstrap),
    lang,
  };
}

export async function renderListingRoute(kind, Page, params) {
  const id = listingId(kind, (await params)?.id);
  const bootstrap = await loadBootstrap(kind);
  return (
    <Providers
      scoped
      bootstrap={bootstrap}
      renderedAt={bootstrap?.createdAt ?? Date.now()}
      staticQuery={id ? `id=${id}` : ""}
    >
      <Page />
    </Providers>
  );
}
