import Page from "../../src/views/CompetitionsPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("nav.competitions", "/competitions", "Compétitions");
}
export default Page;
