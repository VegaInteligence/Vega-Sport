import Page from "../../src/views/PowerRankingPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("nav.powerRanking", "/power-ranking", "Power Ranking");
}
export default Page;
