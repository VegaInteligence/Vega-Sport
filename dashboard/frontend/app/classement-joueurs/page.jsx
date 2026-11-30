import Page from "../../src/views/PlayerRankingPage.jsx";
import { localizedPageMetadata } from "../../src/i18n/server.js";

export async function generateMetadata() {
  return localizedPageMetadata("nav.playerRanking", "/classement-joueurs", "Classement Ballon d’Or");
}
export default Page;
