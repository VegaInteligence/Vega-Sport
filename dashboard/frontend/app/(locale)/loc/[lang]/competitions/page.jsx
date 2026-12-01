import Page from "../../../../../src/views/CompetitionsPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.competitions", "/competitions", "Compétitions", (await params)?.lang);
}

export default Page;
