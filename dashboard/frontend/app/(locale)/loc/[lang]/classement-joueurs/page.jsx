import Page from "../../../../../src/views/PlayerRankingPage.jsx";
import { localizedPageMetadata } from "../../../../../src/i18n/server.js";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return localizedPageMetadata("nav.playerRanking", "/classement-joueurs", "Classement Ballon d’Or", (await params)?.lang);
}

export default function BallonDorRoute() {
  return renderDirectoryRoute("classement-joueurs", Page);
}
