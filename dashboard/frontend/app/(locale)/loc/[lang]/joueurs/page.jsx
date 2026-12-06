import "../../../../../src/research.css";
import Page from "../../../../../src/views/PlayersPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("player", params);
}

export default function PlayersDirectoryRoute() {
  return renderDirectoryRoute("joueurs", Page);
}
