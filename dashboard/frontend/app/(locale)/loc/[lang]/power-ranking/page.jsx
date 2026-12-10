import Page from "../../../../../src/views/PowerRankingPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.powerRanking", "/power-ranking", "Power Ranking", (await params)?.lang);
}

export default function PowerRankingRoute() {
  return renderDirectoryRoute("power-ranking", Page);
}
