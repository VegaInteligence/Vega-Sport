import "../../../../../../../src/competition-selector.css";
import Page from "../../../../../../../src/views/CompetitionsPage.jsx";
import { localizedPageMetadata } from "../../../../../../../src/i18n/server.js";
import { buildListingMetadata, renderListingRoute } from "../../../../../../../src/server/listing-route.jsx";

// One competition's own page (/competitions?id=<id>): the directory's view with its own title and canonical.
export const dynamic = "force-static";
export const revalidate = 300;
export const dynamicParams = true;

export function generateStaticParams() {
  return [];
}

export async function generateMetadata({ params }) {
  const { metadata, canonical, lang } = await buildListingMetadata("competitions", params);
  return metadata || localizedPageMetadata("nav.competitions", canonical, "Compétitions", lang);
}

export default function CompetitionRoute({ params }) {
  return renderListingRoute("competitions", Page, params);
}
