import "../../../../../../../src/competition-selector.css";
import "../../../../../../../src/research.css";
import Page from "../../../../../../../src/views/NationsPage.jsx";
import { localizedPageMetadata } from "../../../../../../../src/i18n/server.js";
import { buildListingMetadata, renderListingRoute } from "../../../../../../../src/server/listing-route.jsx";

// One nation's own page (/nations?id=<id>): the directory's view with its own title and canonical.
export const dynamic = "force-static";
export const revalidate = 300;
export const dynamicParams = true;

export function generateStaticParams() {
  return [];
}

export async function generateMetadata({ params }) {
  const { metadata, canonical, lang } = await buildListingMetadata("nations", params);
  return metadata || localizedPageMetadata("nav.nations", canonical, "Nations", lang);
}

export default function NationRoute({ params }) {
  return renderListingRoute("nations", Page, params);
}
