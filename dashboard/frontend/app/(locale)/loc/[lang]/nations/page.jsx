import "../../../../../src/competition-selector.css";
import "../../../../../src/research.css";
import Page from "../../../../../src/views/NationsPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.nations", "/nations", "Nations", (await params)?.lang);
}

export default function NationsRoute() {
  return renderDirectoryRoute("nations", Page);
}
