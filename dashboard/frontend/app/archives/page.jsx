import Page from "../../src/views/ArchivesPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("nav.archives", "/archives", "Archives");
}
export default Page;
