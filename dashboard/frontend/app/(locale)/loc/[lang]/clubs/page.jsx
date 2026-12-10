import "../../../../../src/research.css";
import "../../../../../src/club-profile.css";
import Page from "../../../../../src/views/ClubsPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";
import { renderDirectoryRoute } from "../../../../../src/server/directory-route.jsx";

export const dynamic = "force-static";
export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("club", params);
}

export default function ClubsDirectoryRoute() {
  return renderDirectoryRoute("clubs", Page);
}
