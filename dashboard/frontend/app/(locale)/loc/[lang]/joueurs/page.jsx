import "../../../../../src/research.css";
import Page from "../../../../../src/views/PlayersPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("player", params);
}

export default Page;
