import Page from "../../../../../src/views/MatchesPage.jsx";
import { buildDirectoryMetadata } from "../../../../../src/server/entity-route.jsx";

export const revalidate = 300;

export async function generateMetadata({ params }) {
  return buildDirectoryMetadata("match", params);
}

export default Page;
