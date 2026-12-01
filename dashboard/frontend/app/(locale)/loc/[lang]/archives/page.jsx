import Page from "../../../../../src/views/ArchivesPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.archives", "/archives", "Archives", (await params)?.lang);
}

export default Page;
