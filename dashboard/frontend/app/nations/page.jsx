import Page from "../../src/views/NationsPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("nav.nations", "/nations", "Nations");
}
export default Page;
