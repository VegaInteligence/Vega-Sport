import Page from "../../../../../src/views/PowerRankingPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.powerRanking", "/power-ranking", "Power Ranking", (await params)?.lang);
}

export default Page;
