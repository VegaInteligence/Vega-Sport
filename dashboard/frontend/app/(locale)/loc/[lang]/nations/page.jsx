import Page from "../../../../../src/views/NationsPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.nations", "/nations", "Nations", (await params)?.lang);
}

export default Page;
