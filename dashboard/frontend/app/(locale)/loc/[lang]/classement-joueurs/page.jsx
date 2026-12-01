import Page from "../../../../../src/views/PlayerRankingPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.playerRanking", "/classement-joueurs", "Classement Ballon d’Or", (await params)?.lang);
}

export default Page;
