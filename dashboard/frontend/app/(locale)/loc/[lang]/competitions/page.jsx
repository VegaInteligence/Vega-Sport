import "../../../../../src/competition-selector.css";
import Page from "../../../../../src/views/CompetitionsPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.competitions", "/competitions", "Compétitions", (await params)?.lang);
}

export default function CompetitionsRoute() {
  return renderDirectoryRoute("competitions", Page);
}
