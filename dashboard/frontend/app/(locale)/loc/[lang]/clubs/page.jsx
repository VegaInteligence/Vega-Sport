import "../../../../../src/research.css";
import Page from "../../../../../src/views/ClubsPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("club", params);
}

export default Page;
