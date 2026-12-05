import "../../../../../src/match-analysis.css";
import "../../../../../src/research.css";
import "../../../../../src/competition-selector.css";
import Page from "../../../../../src/views/MatchesPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("match", params);
}

export default function MatchesRoute() {
  return renderDirectoryRoute("matchs", Page);
}
